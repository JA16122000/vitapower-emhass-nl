"""The supported VitaPower installation profile."""
DOMAIN = "vitapower_setup"
TITLE = "VitaPower installatiehulp"
DRIVER = DOMAIN
LEGACY_DRIVER = "alphaess_modbus_vitapower"
GUARDS = ("input_boolean.vp_control_enabled", "input_boolean.vp_remote_owned")
METER_UNITS = {"grid": ("W", "kW"), "battery": ("W", "kW"), "soc": ("%",),
               "voltage": ("V",), "current": ("A",), "confirmed": ("W", "kW"), "solar": ("W", "kW")}
METER_DRIVER_KEYS = {"battery": "ac_power", "soc": "state_of_charge", "confirmed": "dispatch_power"}
HARDWARE = {
    "writer_number": ("number", "power_setpoint"), "writer_select": ("select", "control_mode"),
    "remote_active": ("binary_sensor", "dispatch_active"), "inverter_voltage": ("sensor", "grid_voltage"),
    "charge_limit": ("sensor", "max_charge_power"), "discharge_limit": ("sensor", "max_discharge_power"),
    "soc_min": ("sensor", "discharge_cutoff_soc"), "soc_max": ("sensor", "charge_cutoff_soc"),
    **{key: ("binary_sensor", key) for key in ("battery_fault", "battery_warning", "inverter_fault", "system_fault")},
}
LIMITS = {"main_limit_a": (63, 0.1, "A"), "branch_limit_a": (16, 0.1, "A"),
          "charge_limit_w": (3680, 10, "W"), "discharge_limit_w": (3680, 10, "W")}
