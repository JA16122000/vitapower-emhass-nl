"""Expose the integrated NL driver through the VitaPower config entry."""

from .driver.diagnostics import async_get_config_entry_diagnostics

__all__ = ["async_get_config_entry_diagnostics"]
