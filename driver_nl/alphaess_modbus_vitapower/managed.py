"""VitaPower NL transport. One HA unit, one command path, matched acknowledgements."""
from dataclasses import replace
from time import monotonic
from homeassistant.exceptions import HomeAssistantError
from modbus_connection import ModbusError
from .passive import ReadOnlyBus
from .vendor.alphaess_modbus_vitapower.dispatch import DISPATCH_ADDRESS,STOP_REGISTERS,DispatchCommand
from .limits import permit,require

class ManagedBus(ReadOnlyBus):
    def __init__(self,unit):
        super().__init__(unit)
        self._writer=unit
        self.controller=None
        self.owned=None
        self.pending=None
        self.last_seen=None
        self.dispatch_reads = 0
        self.dispatch_writes = 0
        self.accepted=0
        self.released=0
        self.rejected=0
        self.last_ack_ms=None
        self.last_ack_power=None
        self.last_ack_command=None
        self.shortened_dispatches=0
        self.submit_step=None

    def fresh_ack(self,key):
        if self.last_seen is None or self._closed:
            return None
        stamp,row=self.last_seen
        if not 0<=monotonic()-stamp<=6 or stamp<=self._received.get(DISPATCH_ADDRESS,(0,0))[1]:
            return None
        return row.get(key)

    def publish(self,reply):
        if self._closed or len(reply)!=9 or reply[0] not in (0,1):
            return
        raw=(reply[1]<<16)+reply[2]
        self.last_seen=(monotonic(),dict(dispatch_active=bool(reply[0]),
            dispatch_power=raw-32000 if raw else None,
            dispatch_duration=(reply[7]<<16)+reply[8],
            dispatch_soc_target=round(reply[6]*0.4,1)))
        for report in tuple(self.listeners):
            self.controller.hass.loop.call_soon(report)

    async def _readback(self):
        self.dispatch_reads += 1
        words=await self._writer.read_holding_registers(DISPATCH_ADDRESS,9)
        if not isinstance(words,(list,tuple)) or len(words)!=9 or words[0] not in (0, 1) or any(
                type(w) is not int or not 0<=w<=65535 for w in words):
            raise ModbusError('Invalid dispatch reply')
        return tuple(words)

    async def submit(self,command):
        """Only dispatch and releasing our own grant may reach FC16."""
        self.submit_step = "bus_wait"
        async with self._io:
            require(not self._closed and self.controller is not None, 'link closed')
            ctrl=self.controller
            start=monotonic()
            try:
                self.submit_step = "pre_read"
                current=await self._readback()
                self.submit_step = "ownership"
                require(not self._closed, 'link closed')
                if current[0]!=0 and current!=self.owned and current!=self.pending:
                    self.owned=self.pending=None
                    raise HomeAssistantError('VitaPower: another dispatch is active')
                if command is None:
                    reply=current
                    if current[0]!=0:
                        self.dispatch_writes += 1
                        self.submit_step = "release_write"
                        await self._writer.write_registers(DISPATCH_ADDRESS,list(STOP_REGISTERS))
                        self.submit_step = "release_readback"
                        reply=await self._readback()
                        if reply[0]!=0:
                            raise ModbusError('Release unconfirmed')
                    self.owned=self.pending=None
                    self.publish(reply)
                    self.released+=1
                    self.last_ack_power=None
                    self.last_ack_command=None
                    return
                self.submit_step = "request_check"
                require(type(command) is DispatchCommand and 1<=command.duration<=21,
                        'invalid command')
                require(self.pending is None and (current[0]==0 or current==self.owned),
                        'ownership change')
                require(ctrl.mode in ('on','off') and
                        -command.power==(ctrl.setpoint if ctrl.mode=='on' else 0),
                        'request superseded')
                if ctrl._holding_owned is not None:
                    require(command.power==0 and current[0]==1 and
                            current==self.owned==ctrl._holding_owned,
                            'normal stop lost ownership')
                if current[0] == 0 and self.pending is None:
                    # A previously accepted grant may have ended while waiting
                    # on the bus. It is no longer proof of an ongoing transfer.
                    self.owned = None
                    self.last_ack_power = None
                    self.last_ack_command = None
                self.submit_step = "second_permit"
                # The hardware stop encoded before waiting for the bus must
                # still match the current policy and the live BMS cutoffs.
                target = permit(ctrl,-command.power)
                require(target is None or target == command.target_soc, 'request superseded')
                self.submit_step = "remaining_time"
                # A slow pre-read can consume whole seconds. Narrow only the
                # duration, after BOTH checks, without resetting either clock.
                # Never rescue a nearly expired request or retry a write.
                remaining = ctrl._duration()
                shortened = command.duration > remaining
                if shortened:
                    require(remaining > 2, 'request expired')
                    command = replace(command, duration=remaining)
                words=command.registers()
                self.pending=tuple(words[:9])
                self.dispatch_writes += 1
                self.submit_step = "write"
                await self._writer.write_registers(DISPATCH_ADDRESS,list(words))
                self.submit_step = "readback"
                reply=await self._readback()
                self.submit_step = "match_ack"
                if reply!=self.pending:
                    raise ModbusError('Dispatch readback mismatch')
                self.owned,self.pending=reply,None
                self.submit_step = "publish_ack"
                self.publish(reply)
                self.accepted+=1
                self.shortened_dispatches += int(shortened)
                self.last_ack_command = command
                self.last_ack_ms=round((monotonic()-start)*1000,1)
                self.last_ack_power=-command.power
            except BaseException as error:
                from .limits import CeasePower
                if not isinstance(error, CeasePower):
                    self.rejected+=1
                raise
