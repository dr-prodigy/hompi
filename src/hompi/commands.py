# Copyright (C)2018-26 Maurizio Montel (dr-prodigy) <dr.prodigy.github@gmail.com>
# This file is part of hompi <https://github.com/dr-prodigy/hompi>
#
# hompi is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# hompi is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with hompi.  If not, see <http://www.gnu.org/licenses/>.

from dataclasses import dataclass
import datetime
import json
from typing import Callable, Optional

from . import db
from .config import config


@dataclass
class ParsedCommand:
    """Normalized representation of an inbound command."""

    command: str
    arg: Optional[str] = None
    value: Optional[str] = None


@dataclass
class CommandResult:
    """Side-effect flags produced by processing pending input commands."""

    sig_command: bool = False
    status_changed: bool = False
    show_ack: bool = False


def parse_command(raw: str) -> ParsedCommand:
    """Parse JSON or legacy ``CMD=arg,val`` command strings."""
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict) or "command" not in payload:
            raise ValueError("Missing 'command' key")
        cmd = str(payload["command"]).upper()
        arg = str(payload["arg"]).upper() if "arg" in payload else None
        value = str(payload["value"]).upper() if "value" in payload else None
        return ParsedCommand(command=cmd, arg=arg, value=value)
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        pass

    parts = raw.split('=')
    if len(parts) <= 1:
        raise ValueError(f"Unrecognized command format: {raw}")

    cmd = parts[0].upper()
    args = parts[1].split(',')
    if len(args) > 1:
        return ParsedCommand(command=cmd, arg=args[0].upper(), value=args[1].upper())
    return ParsedCommand(command=cmd, value=args[0].upper())


class CommandProcessor:
    """Reads queued commands from ``gm_input`` and dispatches them to subsystems."""

    def __init__(
        self,
        io_status,
        lcd,
        ambient_ctrl,
        notifier,
        log_data_fn: Callable[[str], None],
    ) -> None:
        self.io_status = io_status
        self.lcd = lcd
        self.ambient_ctrl = ambient_ctrl
        self.notifier = notifier
        self.log_data = log_data_fn
        self._handlers = {
            'TT': self._handle_tt,
            'TEMP': self._handle_temp,
            'LCD': self._handle_lcd,
            'MESSAGE': self._handle_message,
            'AMBIENT': self._handle_ambient,
            'GATE': self._handle_gate,
            'BUTTON': self._handle_button,
        }

    def process_pending(self, dbmgr=None) -> CommandResult:
        """Consume and execute all queued commands in ``gm_input``."""
        if dbmgr is None:
            dbmgr = db.DatabaseManager()

        rows = dbmgr.query(
            "SELECT id, last_update, data FROM gm_input ORDER BY last_update"
        ).fetchall()

        result = CommandResult()
        for row in rows:
            row_id, data = row[0], row[2]
            dbmgr.query("DELETE FROM gm_input WHERE id = ?", (row_id,))
            self.log_data('INPUT data: {}'.format(data))

            try:
                parsed = parse_command(data)
            except ValueError:
                self.log_data('PARSERROR: {}'.format(data))
                self.notifier.show_message('PARSERROR: {}'.format(data))
                continue

            handler = self._handlers.get(parsed.command)
            if handler is None:
                self.log_data('NOTIMPLEMENTED: {}'.format(data))
            else:
                handler(parsed, data, dbmgr, result)

            if config.MODULE_AMBIENT and result.show_ack:
                self.ambient_ctrl.ambient_ack()

            result.status_changed |= result.sig_command

        return result

    def _handle_tt(self, parsed: ParsedCommand, raw: str, dbmgr, result: CommandResult) -> None:
        try:
            if int(parsed.value):
                dbmgr.query('UPDATE gm_control SET timetable_id = ?', (parsed.value,))
                self.notifier.show_message('TT CHANGE', 'TT CHANGE: {}'.format(parsed.value))
                self.notifier.say('Timetable change')
                result.sig_command = result.show_ack = True
        except Exception as exc:
            self.log_data('PARSERROR ({}): {}'.format(raw, exc))

    def _handle_temp(self, parsed: ParsedCommand, raw: str, dbmgr, result: CommandResult) -> None:
        try:
            if int(parsed.arg) and float(parsed.value):
                dbmgr.query(
                    'UPDATE gm_temp SET temp_c = ? WHERE id = ?',
                    (parsed.value, parsed.arg),
                )
                result.sig_command = result.show_ack = True
                self.notifier.show_message(
                    'TP CHANGE', 'TP CHANGE ({}): {}'.format(parsed.arg, parsed.value)
                )
                self.notifier.say('Temperature change: ' + parsed.value + ' degrees')
        except Exception as exc:
            self.log_data('PARSERROR ({}): {}'.format(raw, exc))

    def _handle_lcd(self, parsed: ParsedCommand, raw: str, dbmgr, result: CommandResult) -> None:
        if parsed.value == '0':
            self.lcd.set_backlight(
                0, datetime.datetime.now() + datetime.timedelta(hours=4)
            )
            self.notifier.say('Display off')
        else:
            self.notifier.show_message('LCD ON')
            self.notifier.say('Display on')
            self.lcd.set_backlight(1)
        result.show_ack = True

    def _handle_message(self, parsed: ParsedCommand, raw: str, dbmgr, result: CommandResult) -> None:
        self.io_status.send_message(parsed.value)
        self.notifier.show_message('', 'MESSAGE: {}'.format(parsed.value))
        self.notifier.say('Message: {}'.format(parsed.value))
        result.status_changed = result.show_ack = True

    def _handle_ambient(self, parsed: ParsedCommand, raw: str, dbmgr, result: CommandResult) -> None:
        if not config.MODULE_AMBIENT:
            return
        try:
            arg = parsed.arg or 'COLOR'
            value = parsed.value
            until = datetime.datetime.now() + datetime.timedelta(hours=4)

            if arg == 'COLOR':
                self.ambient_ctrl.set_ambient_color(value, until)
                self.notifier.show_message('AMBIENT', 'AMBIENT COLOR: #{}'.format(value))
                self.notifier.say('Ambient color')
            elif arg == 'COLOR_HS':
                self.ambient_ctrl.set_ambient_color_hs(value, until)
                self.notifier.show_message('AMBIENT', 'AMBIENT COLOR_HS: #{}'.format(value))
                self.notifier.say('Ambient color')
            elif arg == 'BRIGHTNESS':
                self.ambient_ctrl.set_ambient_brightness(value)
                self.notifier.show_message('AMBIENT', 'AMBIENT BRIGHTNESS: #{}'.format(value))
                self.notifier.say('Ambient brightness')
            elif arg == 'STATUS':
                self.ambient_ctrl.set_ambient_on_off(value == 'ON', until)
                self.notifier.show_message('AMBIENT', 'AMBIENT STATUS: {}'.format(value))
                self.notifier.say('Ambient status {}'.format(value))
            else:
                try:
                    self.ambient_ctrl.set_ambient_effect(arg, value, until)
                    self.notifier.show_message('AMBIENT', 'AMBIENT {}'.format(arg))
                    self.notifier.say('Ambient effect')
                except Exception as exc:
                    self.log_data('PARSERROR ({}): {}'.format(raw, exc))
            self.io_status.set_ambient(self.ambient_ctrl)
        except Exception as exc:
            self.log_data('PARSERROR ({}): {}'.format(raw, exc))

    def _handle_gate(self, parsed: ParsedCommand, raw: str, dbmgr, result: CommandResult) -> None:
        for index, button in enumerate(config.BUTTONS):
            if button[1].upper() == 'GATE':
                self._trigger_button(index, 'GATE', 'GATE OPEN', 'Gate open', result)
                break

    def _handle_button(self, parsed: ParsedCommand, raw: str, dbmgr, result: CommandResult) -> None:
        try:
            button_no = int(parsed.value)
            if 0 <= button_no < len(config.BUTTONS):
                self._trigger_button(
                    button_no,
                    'BUTTON{}'.format(button_no),
                    '',
                    'Function {}'.format(button_no),
                    result,
                )
        except Exception as exc:
            self.log_data('PARSERROR ({}): {}'.format(raw, exc))
            self.notifier.show_message('', 'PARSERROR: {}'.format(raw))

    def _trigger_button(
        self,
        index: int,
        lcd_msg: str,
        telegram_msg: str,
        speech_msg: str,
        result: CommandResult,
    ) -> None:
        if not self.io_status.sw_status[index]:
            self.io_status.send_switch_command(index)
            result.show_ack = True
            self.notifier.show_message(lcd_msg, telegram_msg)
            self.notifier.say(speech_msg)
