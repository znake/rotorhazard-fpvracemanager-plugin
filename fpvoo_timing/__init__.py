"""RotorHazard package entry point for the FPVOOE timing bridge.

Only the standard library is imported at module scope so the package can be
imported for tests outside RotorHazard.  RotorHazard modules and gevent are
imported lazily inside :func:`initialize`.
"""

from __future__ import annotations

import logging
from pathlib import Path


def initialize(rhapi: object) -> None:
    """Register FPVOOE options and event handlers with RotorHazard."""
    from Database import HeatAdvanceType, ProgramMethod
    from eventmanager import Evt
    from RHUI import UIField, UIFieldType

    from .plugin import Plugin

    rhapi.config.register_section("FPVOOE")
    _register_options(rhapi, UIField, UIFieldType)
    plugin = Plugin(
        rhapi,
        assign_method=ProgramMethod.ASSIGN,
        heat_advance_none=HeatAdvanceType.NONE,
        state_path=Path(__file__).resolve().parent.parent.parent / "fpvoo_timing_state.json",
        logger=logging.getLogger("fpvoo_timing"),
    )

    def _start(_args: object) -> object:
        return plugin.start()

    rhapi.events.on(Evt.STARTUP, _start, unique=True, name="fpvoo_timing_startup")
    rhapi.events.on(
        Evt.SHUTDOWN, lambda _args: plugin.stop(), priority=99, unique=True,
        name="fpvoo_timing_shutdown"
    )
    rhapi.events.on(
        Evt.LAPS_SAVE, plugin.on_laps_save, unique=True, name="fpvoo_timing_laps_save"
    )


def _register_options(rhapi: object, ui_field: object, ui_field_type: object) -> None:
    """Register the four persisted options the bridge reads every cycle."""
    rhapi.fields.register_option(
        ui_field(
            "fpvoo_base_url",
            "FPVOOE Race Manager URL",
            field_type=ui_field_type.TEXT,
            value="",
            desc="Base URL of the FPVOOE Race Manager, for example https://racemanager.fpvooe.com",
            persistent_section="FPVOOE",
        )
    )
    rhapi.fields.register_option(
        ui_field(
            "fpvoo_token",
            "FPVOOE timing token",
            field_type=ui_field_type.PASSWORD,
            value="",
            desc="Bearer token created for this RotorHazard provider in the race admin",
            persistent_section="SECRETS",
        )
    )
    rhapi.fields.register_option(
        ui_field(
            "fpvoo_poll_interval_s",
            "FPVOOE poll interval (seconds)",
            field_type=ui_field_type.BASIC_INT,
            value=3,
            desc="Seconds between assignment polls",
            persistent_section="FPVOOE",
        )
    )
    rhapi.fields.register_option(
        ui_field(
            "fpvoo_enabled",
            "FPVOOE bridge enabled",
            field_type=ui_field_type.CHECKBOX,
            value=True,
            desc="Poll for assignments and report evidence",
            persistent_section="FPVOOE",
        )
    )
