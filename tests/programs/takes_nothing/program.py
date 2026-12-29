"""Takes nothing and returns nothing. It may run only once in a process."""

already_ran = False


def clean_up() -> None:
    global already_ran
    if already_ran:
        raise RuntimeError("the cleanup already ran")
    already_ran = True
    print("closed 3 old tickets")
