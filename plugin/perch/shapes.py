"""Which commands Claude may run without a question: one everyday `perch` command, with plain words
or quoted text that no shell changes. Anything joined on, filled in or run inside it still asks."""

from __future__ import annotations

import re

_EVERYDAY = "post|card|ask|read|react|name|leave|join|help"

# In each list the parts begin with different characters, so there is only one way to read a word.
_BASH = r"""(?:
    [A-Za-z0-9_@%+=:,./!-]
  | [^\x00-\x7f]
  | '[^']*'
  | "(?:[^"$`\\]|\\[\x20-\x7e])*"
  | \\['"]
)+"""
# PowerShell takes curly quotes for quotes, has more kinds of space than the space bar, and looks
# for a property after 'text'. so quotes stand alone.
_POWERSHELL = r"""(?:
    (?: [A-Za-z0-9_+=:./\\!-]
      | [^\x00-\xa0\u1680\u180e\u2000-\u200c\u200e-\u206f\u3000\ufeff]
      | \u200d )+
  | '(?:[^'\u2018-\u201b]|'')*'
  | "(?:[^"\u201c-\u201f$`]|"")*"
)"""
_SHAPES = {
    # zsh turns =ls into /bin/ls
    shell: re.compile(rf"perch[ ](?:private[ ]on|(?:{_EVERYDAY})(?:[ ]+(?!=){word})*)", re.VERBOSE)
    for shell, word in (("Bash", _BASH), ("PowerShell", _POWERSHELL))
}


def everyday(command: str, shell: str) -> bool:
    return bool(_SHAPES[shell].fullmatch(command.strip(" \n")))
