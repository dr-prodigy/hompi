# Copyright (C)2018-26 Maurizio Montel (dr-prodigy) <dr.prodigy.github@gmail.com>
# This file is part of hompi <https://github.com/dr-prodigy/hompi>

import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from hompi.config import config
from hompi.thermostat import TemperatureSampler, ThermostatController


def _make_io_status(**overrides):
    now = datetime.datetime(2026, 12, 2, 12, 0, 0)
    defaults = dict(
        heating_status="off",
        short_mode_desc="A",
        int_temp_c=18.0,
        req_temp_c=20.0,
        last_change=(now - datetime.timedelta(minutes=30)).isoformat(),
        hompi_slaves={},
        areas={},
        main_area_id=0,
        sw_sig=[False, False],
        sw_status=[False, False],
        update=MagicMock(),
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_sampler_weighted_average_and_flush(monkeypatch):
    monkeypatch.setattr(config, "TEST_MODE", 0)
    monkeypatch.setattr(config, "MODULE_TEMP", True)
    sensor = MagicMock()
    sensor.read_temp.side_effect = [19.0, 21.0]
    io_status = _make_io_status()

    sampler = TemperatureSampler()
    sampler.sample(sensor, io_status, update_io_secs=10.0, get_temp_secs=20.0)
    sampler.sample(sensor, io_status, update_io_secs=10.0, get_temp_secs=20.0)
    sampler.flush_to_status(io_status)

    # Second sample has higher weight, so weighted mean > 20.0
    assert 20.0 < io_status.int_temp_c < 21.0
    assert sampler.avg_sum == 0.0


def test_sampler_skips_invalid_temps(monkeypatch):
    monkeypatch.setattr(config, "TEST_MODE", 0)
    sensor = MagicMock()
    sensor.read_temp.side_effect = [0.0, 55.0]
    io_status = _make_io_status()

    sampler = TemperatureSampler()
    sampler.sample(sensor, io_status, 10.0, 20.0)
    sampler.sample(sensor, io_status, 10.0, 20.0)
    assert sampler.avg_sum == 0.0


def test_thermostat_transitions_off_to_warming_to_on(monkeypatch):
    monkeypatch.setattr(config, "TEST_MODE", 0)
    monkeypatch.setattr(config, "MODULE_TEMP", True)
    monkeypatch.setattr(config, "MODULE_TRV", False)
    monkeypatch.setattr(config, "THERMOSTAT_MODE", 1)
    monkeypatch.setattr(config, "HEATING_THRESHOLD", 0.5)
    monkeypatch.setattr(config, "THERMO_CHANGE_MINS", 5)
    monkeypatch.setattr(config, "BUTTONS", [])

    t0 = datetime.datetime(2026, 12, 2, 12, 0, 0)
    io_status = _make_io_status(
        heating_status="off",
        int_temp_c=19.0,
        req_temp_c=20.0,
        last_change=(t0 - datetime.timedelta(minutes=10)).isoformat(),
    )
    sensor = MagicMock()
    ctrl = ThermostatController(button_count=0)

    changed = ctrl.compute_status(io_status, sensor, last_temp=19.0, now=t0)
    assert changed is True
    assert io_status.heating_status == "warming"
    sensor.set_heating.assert_called_once_with(True)

    # After THERMO_CHANGE_MINS, transitions from warming -> on
    t1 = t0 + datetime.timedelta(minutes=6)
    changed = ctrl.compute_status(io_status, sensor, last_temp=19.0, now=t1)
    assert changed is True
    assert io_status.heating_status == "on"


def test_thermostat_switch_pulse_timeout(monkeypatch):
    monkeypatch.setattr(config, "TEST_MODE", 0)
    monkeypatch.setattr(config, "MODULE_TEMP", False)
    monkeypatch.setattr(config, "MODULE_TRV", False)
    monkeypatch.setattr(config, "BUTTONS", [(17, "GATE")])
    monkeypatch.setattr(config, "BUTTON_DURATION_SECS", 2)

    t0 = datetime.datetime(2026, 12, 2, 12, 0, 0)
    io_status = _make_io_status(
        short_mode_desc="O",
        sw_sig=[True],
        sw_status=[False],
        last_change=(t0 - datetime.timedelta(minutes=10)).isoformat(),
    )
    sensor = MagicMock()
    ctrl = ThermostatController(button_count=1)

    ctrl.compute_status(io_status, sensor, now=t0)
    assert io_status.sw_sig[0] is False
    assert io_status.sw_status[0] is True
    sensor.set_switch.assert_called_with(17, True)

    t1 = t0 + datetime.timedelta(seconds=3)
    ctrl.compute_status(io_status, sensor, now=t1)
    assert io_status.sw_status[0] is False
    sensor.set_switch.assert_called_with(17, False)
