import pathlib, sys
_ROOT = pathlib.Path(__file__).resolve().parent.parent
for _p in (str(_ROOT), str(_ROOT / "core"), str(_ROOT / "features"), str(_ROOT / "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
