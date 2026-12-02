# Copyright (C)2018-26 Maurizio Montel (dr-prodigy) <dr.prodigy.github@gmail.com>
# This file is part of hompi <https://github.com/dr-prodigy/hompi>

from types import SimpleNamespace
from unittest.mock import MagicMock

from hompi.config import config
from hompi.telemetry import TelemetryStore, update_aphorism, update_meteo


def test_update_output_parameterizes_sql_and_invokes_callback(monkeypatch):
    monkeypatch.setattr(config, "IMAGE_PATH", "res/images")
    io_status = SimpleNamespace(
        current_image="",
        last_update="",
        get_output=lambda: '{"status":"O\'K"}',
    )
    dbmgr = MagicMock()
    on_change = MagicMock()
    store = TelemetryStore()

    updated = store.update_output(io_status, on_change_fn=on_change, dbmgr=dbmgr)
    assert updated is True
    on_change.assert_called_once()
    dbmgr.query.assert_called_once_with(
        "UPDATE gm_output SET data = ?, last_update = strftime('%s','now') WHERE id = 0",
        ('{"status":"O\'K"}',),
    )

    # Second call with identical output is a no-op
    assert store.update_output(io_status, on_change_fn=on_change, dbmgr=dbmgr) is False


def test_log_data_parameterizes_sql(monkeypatch):
    monkeypatch.setattr(config, "MODULE_DB_LOG", True)
    monkeypatch.setattr(config, "MODULE_METEO", True)
    monkeypatch.setattr(config, "TEST_MODE", 0)
    io_status = SimpleNamespace(
        int_temp_c=20.5,
        ext_temp_c=8.0,
        req_temp_c=21.0,
        hompi_slaves={1: {"int_temp_c": 19.2}},
        get_output=lambda: "{}",
    )
    dbmgr = MagicMock()
    store = TelemetryStore()

    store.log_data(io_status, ".", dbmgr=dbmgr)
    sql, params = dbmgr.query.call_args[0]
    assert "INSERT INTO gm_log" in sql
    assert params == (20.5, 8.0, 21.0, ".", "19.2")


def test_update_meteo_and_aphorism():
    io_status = SimpleNamespace(
        place="",
        weather="",
        ext_temp_c=0,
        humidity=0,
        pressure=0.0,
        wind=0.0,
        aphorism_text="",
        aphorism_author="",
    )
    sensor = MagicMock()
    sensor.get_meteo.return_value = {
        "name": "Milan",
        "weather": [{"main": "Clear"}],
        "main": {"temp": 12.5, "humidity": 60, "pressure": 1015},
        "wind": {"speed": 3.4},
    }
    sensor.get_aphorism.return_value = {"quote": " Stay curious ", "author": " Ada "}

    log_fn = MagicMock()
    update_meteo(io_status, sensor, log_fn)
    update_aphorism(io_status, sensor, log_fn)

    assert io_status.place == "Milan"
    assert io_status.weather == "Clear"
    assert io_status.ext_temp_c == 12.5
    assert io_status.aphorism_text == "Stay curious"
    assert io_status.aphorism_author == "Ada"
    log_fn.assert_not_called()
