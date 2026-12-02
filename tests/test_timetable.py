# Copyright (C)2018-26 Maurizio Montel (dr-prodigy) <dr.prodigy.github@gmail.com>
# This file is part of hompi <https://github.com/dr-prodigy/hompi>

import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from hompi.config import config
from hompi.timetable import TimetableManager, build_holiday_calendar


def _make_cursor(fetchone=None, fetchall=None):
    cur = MagicMock()
    cur.fetchone.return_value = fetchone
    cur.fetchall.return_value = fetchall or []
    cur.__iter__ = lambda self: iter(fetchall or [])
    return cur


def test_build_holiday_calendar_defaults_to_it():
    cal = build_holiday_calendar("")
    assert "2026-12-25" in cal


def test_timetable_refresh_uses_parameterized_queries(monkeypatch):
    monkeypatch.setattr(config, "MODULE_TRV", False)
    io_status = SimpleNamespace(
        main_area_id=0,
        mode_id=0,
        mode_desc="",
        timetable_desc="",
        short_mode_desc="",
        day_type_desc="",
        req_temp_c=0.0,
        req_start_time=0,
        req_end_time=0,
        req_temp_desc="",
        hompi_slaves={},
        areas={},
        req_area_temps="",
        temperatures=[],
    )
    io_system = SimpleNamespace(temperatures=[])
    sensor = MagicMock()
    mqtt_client = MagicMock()

    # Control row: monday=10, pre_holiday=20, holiday=30
    control_row = (1, "Winter", "W", 10, 10, 10, 10, 10, 11, 12, 20, 30, 5)
    slot_row = (2, "Workday", 800, 0, "Comfort", 21.0, 10, 99)
    next_row = (2200, 0)
    temp_rows = [(1, "Economy", 17.0), (2, "Comfort", 21.0)]

    dbmgr = MagicMock()
    dbmgr.query.side_effect = [
        _make_cursor(fetchone=control_row),
        _make_cursor(fetchone=slot_row),
        _make_cursor(fetchone=next_row),
        _make_cursor(fetchall=temp_rows),
    ]

    # Wednesday (not a holiday, not pre-holiday)
    now = datetime.datetime(2026, 12, 2, 9, 0, 0)
    mgr = TimetableManager(io_status, io_system, sensor, mqtt_client, holiday_list={})
    changed = mgr.refresh(900, now=now, dbmgr=dbmgr)

    assert changed is True
    assert io_status.mode_id == 1
    assert io_status.req_temp_c == 21.0
    assert io_status.req_end_time == 2200
    assert io_status.main_area_id == 5
    assert len(io_status.temperatures) == 2

    # Verify parameterized queries were used for slot and next-change lookups
    assert dbmgr.query.call_args_list[1][0][1] == (10, 900)
    assert dbmgr.query.call_args_list[2][0][1] == (10, 2)
