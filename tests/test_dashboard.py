# Copyright (C)2018-26 Maurizio Montel (dr-prodigy) <dr.prodigy.github@gmail.com>
# This file is part of hompi <https://github.com/dr-prodigy/hompi>

from hompi.dashboard import Dashboard, LCD_COLUMNS, LCD_ROWS


def test_echo_display_saves_and_restores_cursor(capsys):
    dash = Dashboard.__new__(Dashboard)
    dash._is_backlit = True

    dash.echo_display([" " * LCD_COLUMNS] * LCD_ROWS)
    out = capsys.readouterr().out

    assert out.startswith("\x1b7\x1b[H")
    assert out.endswith("\x1b8")
