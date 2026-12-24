"""The small memory drawings on the chapter openers. They show the idea, not data."""

COLS, ROWS, SIZE, STEP = 32, 6, 19, 22


def cell(x: int, y: int, kind: str = "") -> str:
    return f'<rect x="{x * STEP + 1}" y="{y * STEP + 1}" width="{SIZE}" height="{SIZE}" rx="2"{f' class="{kind}"' if kind else ""}/>'


def block(left: int, width: int, kind: str = "", special: dict | None = None) -> str:
    special = special or {}
    return "".join(cell(left + x, y, special.get((x, y), kind)) for y in range(ROWS) for x in range(width))


def hot(*spots: tuple[int, int]) -> dict:
    return dict.fromkeys(spots, "h")


FEW = hot((2, 1), (3, 1), (4, 1), (7, 3), (8, 3), (1, 4))


def promise() -> str:
    return block(0, COLS, "", hot((2, 1), (3, 1), (4, 1), (5, 1), (13, 3), (14, 3), (15, 3), (24, 4), (25, 4), (8, 5)))


def file() -> str:
    return block(0, 14, "f", FEW) + block(18, 14, "", FEW)


def share() -> str:
    return block(0, 8, "f") + block(12, 8, "f", hot((2, 1), (3, 1), (6, 4))) + block(24, 8, "f", hot((4, 2), (1, 4), (2, 4), (3, 4)))


def process() -> str:
    inside = {(x, y): "f" for x in range(11, 21) for y in range(1, 5)} | hot((12, 2), (13, 2), (14, 2), (18, 3))
    return block(0, COLS, "", inside) + f'<rect class="w" x="{11 * STEP - 1}" y="{STEP - 1}" width="{10 * STEP + 1}" height="{4 * STEP + 1}" rx="3"/>'


def snapshot() -> str:
    return block(0, 8, "h") + block(12, 8) + block(24, 8, "", hot((1, 1), (2, 1), (3, 1), (5, 3), (6, 3), (2, 5)))


def idle() -> str:
    rows = [(0, 1, 2, 17, 18), (4, 5, 26), (0, 11, 12, 13, 14), (22, 23), (7, 8, 9, 30, 31), (2, 19, 20)]
    return block(0, COLS, "", hot(*((x, y) for y, row in enumerate(rows) for x in row)))


MOTIFS = {
    "1": (promise, "Outlined: memory a program asked for. Filled: the little it has touched."),
    "2": (file, "Left: a file on disk. Right: a map of it, holding only the pages that were read."),
    "3": (share, "Three programs, one shared copy. Only the bright pages are their own."),
    "4": (process, "The laptop's memory, with one process in it. That process is the whole virtual machine."),
    "5": (snapshot, "Awake, asleep, and awake again with only what it needs."),
    "6": (idle, "Six machines over time. Bright is work, and the rest is waiting."),
}


def motif(number: str) -> str:
    draw, caption = MOTIFS[number]
    return (f'<svg viewBox="0 0 {COLS * STEP - 1} {ROWS * STEP}" aria-hidden="true">{draw()}</svg>'
            f'<p class="cap">{caption}</p>')
