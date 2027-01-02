# Embedded under vitapower_setup, December 2026. See WIJZIGINGEN.txt.
# Modified for VitaPower EMHASS offline integration, 2026-12-18. See WIJZIGINGEN.txt.
"""Constants for the AlphaESS VitaPower integration."""

DOMAIN = "vitapower_setup"
ATTR_MANUFACTURER = "AlphaESS"

DEFAULT_NAME = "VitaPower"
MODEL = "VitaPower 3600 AC"
DEFAULT_PORT = 502
DRIVER_VERSION = "2027.1.0b10"
MAX_CHARGE_W = 3680
SCAN_INTERVAL = 0.900
SETTINGS_SCAN_INTERVAL = 300

CONF_UNIT_ID = "unit_id"
CONF_READ_ONLY = "read_only"

# Legacy b37 names retained for import compatibility. The controller never
# renews a grant automatically and uses its own shorter lease and write margin.
KEEPALIVE_INTERVAL = 60
DISPATCH_DURATION = 300

# Control modes. DAO writes "on" and "off": set "entity set operating mode on"
# and "entity set operating mode off" to these.
MODE_ON = "on"
"""Follow the power setpoint."""
MODE_OFF = "off"
"""Hold the battery idle at 0 W."""
MODE_AUTO = "auto"
"""Relinquish an active grant. A passive observer never writes."""
CONTROL_MODES = [MODE_ON, MODE_OFF, MODE_AUTO]

# Legacy UI defaults. Control requires explicit valid cut-offs.
DEFAULT_CHARGE_CUTOFF = 100
DEFAULT_DISCHARGE_CUTOFF = 10
