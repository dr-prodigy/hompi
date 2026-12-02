# Copyright (C)2018-26 Maurizio Montel (dr-prodigy) <dr.prodigy.github@gmail.com>
# This file is part of hompi <https://github.com/dr-prodigy/hompi>

from unittest.mock import MagicMock, patch

import pytest

from hompi.service import HompiService


def _make_service():
    return HompiService(
        io_status=MagicMock(),
        io_system=MagicMock(),
        sensor=MagicMock(),
        lcd=MagicMock(),
        ambient_ctrl=MagicMock(),
        mqtt_client=MagicMock(),
        scheduler=MagicMock(),
        temp_sampler=MagicMock(),
        thermostat=MagicMock(),
        telemetry=MagicMock(),
        timetable_mgr=MagicMock(),
        notifier=MagicMock(),
        command_processor=MagicMock(),
    )


def test_shutdown_cleans_up_once_and_flushes_db():
    svc = _make_service()

    with patch("hompi.service.db.flush") as mock_flush, patch(
        "hompi.service.pidfile.remove_pid"
    ) as mock_remove_pid:
        svc.shutdown(announce=True)
        svc.shutdown(announce=True)

    svc.telemetry.log_data.assert_called_once_with(svc.io_status, "stop")
    svc.notifier.show_message.assert_called_once_with("STOP", "HOMPI STOP")
    svc.sensor.cleanup.assert_called_once()
    svc.lcd.cleanup.assert_called_once()
    svc.ambient_ctrl.reset.assert_called_once()
    svc.io_status.set_ambient.assert_called_once_with(svc.ambient_ctrl)
    svc.mqtt_client.cleanup.assert_called_once()
    mock_flush.assert_called_once()
    mock_remove_pid.assert_called_once()


def test_sighup_handler_sets_sig_command():
    svc = _make_service()
    assert svc.sig_command is False
    svc._sighup_handler(1, None)
    assert svc.sig_command is True


def test_sigterm_handler_shuts_down_and_exits():
    svc = _make_service()
    with patch.object(svc, "shutdown") as mock_shutdown, pytest.raises(SystemExit) as exc:
        svc._sigterm_handler(15, None)
    assert exc.value.code == 0
    mock_shutdown.assert_called_once_with(announce=True)
