"""Expose the integrated NL driver through the VitaPower config entry."""

from .driver.number import async_setup_entry

PARALLEL_UPDATES = 1

__all__ = ["async_setup_entry"]
