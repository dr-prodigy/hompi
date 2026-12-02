# Copyright (C)2018-26 Maurizio Montel (dr-prodigy) <dr.prodigy.github@gmail.com>
# This file is part of hompi <https://github.com/dr-prodigy/hompi>

from unittest.mock import MagicMock, patch

from hompi.config import config
from hompi.notifier import Notifier


def test_show_message_updates_lcd_without_telegram(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_TELEGRAM", False)
    lcd = MagicMock()
    notifier = Notifier(lcd, MagicMock())

    with patch("hompi.notifier.os_async_command") as mock_cmd:
        notifier.show_message("HELLO")

    mock_cmd.assert_not_called()
    lcd.show_command.assert_called_once_with("HELLO")


def test_show_message_falls_back_to_lcd_message_for_telegram(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_TELEGRAM", True)
    monkeypatch.setattr(config, "TELEGRAM_TOKEN", "tok")
    monkeypatch.setattr(config, "TELEGRAM_CHATID", "cid")
    lcd = MagicMock()
    notifier = Notifier(lcd, MagicMock())

    with patch("hompi.notifier.os_async_command") as mock_cmd:
        notifier.show_message("LCD_TEXT")

    mock_cmd.assert_called_once()
    args = mock_cmd.call_args[0][0]
    assert args[:5] == ["telegram", "-t", "tok", "-c", "cid"]
    assert args[5].endswith(": LCD_TEXT")
    lcd.show_command.assert_called_once_with("LCD_TEXT")


def test_say_appends_status_when_requested(monkeypatch):
    monkeypatch.setattr(config, "MODULE_SPEECH", True)
    monkeypatch.setattr(config, "SPEECH_COMMAND", 'espeak "{}"')
    io_status = MagicMock()
    io_status.get_status_text.return_value = "Comfort 21C"
    notifier = Notifier(MagicMock(), io_status)

    with patch("hompi.notifier.subprocess.Popen") as mock_popen:
        notifier.say("Changed", say_status=True)

    mock_popen.assert_called_once()
    cmd = mock_popen.call_args[0][0]
    assert cmd == ["espeak", "HOMPI - Changed - Comfort 21C"]
