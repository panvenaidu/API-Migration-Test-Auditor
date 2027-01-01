"""Text from a project, such as a file name or a test's output, made safe to print.

A terminal obeys control characters: they can clear the screen, change the window title or hide
what came before. Such text is shown with the characters written out, as in \\x1b.
"""

from unicodedata import category


def printable(text: str) -> str:
    """The text with each control or hidden character written out. Line breaks and tabs stay."""
    return "".join(
        letter
        if letter in "\n\t" or category(letter) not in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        else letter.encode("unicode_escape", "backslashreplace").decode()
        for letter in text
    )


def one_line(text: str) -> str:
    """As printable(), and a line break is written out too, so a name stays on its own line."""
    return printable(text).replace("\n", "\\n")
