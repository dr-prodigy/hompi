# Copyright (C)2018-26 Maurizio Montel (dr-prodigy) <dr.prodigy.github@gmail.com>
# This file is part of hompi <https://github.com/dr-prodigy/hompi>

from unittest.mock import MagicMock

import pytest

from hompi.commands import CommandProcessor, ParsedCommand, parse_command
from hompi.config import config


def test_parse_command_json_and_legacy():
    assert parse_command('{"command": "tt", "value": 2}') == ParsedCommand("TT", None, "2")
    assert parse_command('{"command": "temp", "arg": 1, "value": 21.5}') == ParsedCommand("TEMP", "1", "21.5")
    assert parse_command("TT=3") == ParsedCommand("TT", None, "3")
    assert parse_command("TEMP=1,20.5") == ParsedCommand("TEMP", "1", "20.5")


def test_parse_command_invalid_raises():
    with pytest.raises(ValueError):
        parse_command("GARBAGE")
    with pytest.raises(ValueError):
        parse_command('{"not_command": 1}')


def _make_db(rows):
    cursor = MagicMock()
    cursor.fetchall.return_value = rows
    dbmgr = MagicMock()
    dbmgr.query.return_value = cursor
    return dbmgr


def test_command_processor_tt_parameterizes_delete_and_update(monkeypatch):
    monkeypatch.setattr(config, "MODULE_AMBIENT", False)
    dbmgr = _make_db([(42, 1000, '{"command": "TT", "value": 3}')])
    notifier = MagicMock()
    proc = CommandProcessor(MagicMock(), MagicMock(), MagicMock(), notifier, MagicMock())

    res = proc.process_pending(dbmgr=dbmgr)

    assert res.sig_command is True
    assert res.status_changed is True
    dbmgr.query.assert_any_call("DELETE FROM gm_input WHERE id = ?", (42,))
    dbmgr.query.assert_any_call("UPDATE gm_control SET timetable_id = ?", ("3",))
    notifier.show_message.assert_called_once_with("TT CHANGE", "TT CHANGE: 3")


def test_command_processor_gate_and_button(monkeypatch):
    monkeypatch.setattr(config, "MODULE_AMBIENT", False)
    monkeypatch.setattr(config, "BUTTONS", [(17, "GATE"), (27, "LIGHT")])
    io_status = MagicMock()
    io_status.sw_status = [False, False]
    notifier = MagicMock()

    dbmgr = _make_db([
        (1, 100, "GATE=1"),
        (2, 101, "BUTTON=1"),
    ])
    proc = CommandProcessor(io_status, MagicMock(), MagicMock(), notifier, MagicMock())
    res = proc.process_pending(dbmgr=dbmgr)

    assert res.show_ack is True
    io_status.send_switch_command.assert_any_call(0)
    io_status.send_switch_command.assert_any_call(1)
