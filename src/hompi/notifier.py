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

import shlex
import socket
import subprocess

from .config import config
from .utils import LOG_INFO, log_stderr, log_stdout, os_async_command


class Notifier:
    """Dispatches user notifications to LCD, Telegram, and speech synthesis."""

    def __init__(self, lcd, io_status) -> None:
        self.lcd = lcd
        self.io_status = io_status

    def show_message(self, lcd_message: str, telegram_message: str = "") -> None:
        """Display a command banner on the LCD and optionally send via Telegram."""
        log_stdout('HOMPI', 'Message: [{}] - {}'.format(lcd_message, telegram_message), LOG_INFO)
        if config.ENABLE_TELEGRAM:
            if telegram_message == "":
                telegram_message = lcd_message
            if telegram_message != "":
                telegram_message = "{}: {}".format(
                    socket.gethostname(), telegram_message)
                os_async_command(
                    [
                        'telegram',
                        '-t', str(config.TELEGRAM_TOKEN or ''),
                        '-c', str(config.TELEGRAM_CHATID or ''),
                        telegram_message,
                    ]
                )
        if lcd_message != "":
            self.lcd.show_command(lcd_message)

    def say(self, message: str, say_status: bool = False) -> None:
        """Speak ``message`` (and optionally current status) via SPEECH_COMMAND."""
        if config.MODULE_SPEECH:
            message = 'HOMPI - ' + message \
                + (' - ' + self.io_status.get_status_text() if say_status else '')
            log_stdout('HOMPI', 'saying: {}'.format(message), LOG_INFO)
            try:
                tokens = shlex.split(config.SPEECH_COMMAND)
                cmd = [t.replace('{}', message) for t in tokens]
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception as exc:
                log_stderr('say() error: {}'.format(exc))
