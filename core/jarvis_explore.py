"""Discover reversible navigation operations exposed by the foreground app."""
from dataclasses import dataclass
import re
import time

_GENERIC = {"more", "more options", "more actions", "more settings", "options",
            "show more", "menu", "main menu", "all options", "advanced", "advanced options"}
_SKIP = set("the a an to in for my this that show me open select find click please on and change switch set choose".split())


def words(s):
    return " ".join(re.findall(r"\w+", s.casefold()))


def relevant(name, target):
    label = words(name)
    if not label or label in _SKIP:
        return 0
    if label == words(target):
        return 3
    if " " + label + " " in " " + words(target) + " ":
        return 2
    return int(bool((set(label.split()) - _SKIP) & (set(words(target).split()) - _SKIP)))


@dataclass(frozen=True)
class Path:
    kind: str
    name: str
    identity: tuple
    direction: str = ""
    percent: float = -1
    center: tuple = ()

    def describe(self):
        result = dict(operation=self.kind, label=self.name[:100], center=self.center)
        if self.direction:
            result.update(direction=self.direction, percent=self.percent)
        return result


def _paths(core, target):
    """Yield candidate/control pairs only while the caller owns the UIA apartment."""
    a = core.auto
    ui = core._get_fast_uia()
    root = core._uia_root("active")
    if not ui or not root:
        return
    doc = core._browser_document_root(root)
    root = doc if doc is not None else root
    props = a.PropertyId
    scroll = props.IsScrollPatternAvailableProperty
    expand = props.IsExpandCollapsePatternAvailableProperty
    item = props.IsScrollItemPatternAvailableProperty
    # Include virtualized items with empty bounding boxes. They are only
    # eligible for ScrollIntoView, never a coordinate click.
    conditions = [ui.CreatePropertyCondition(p, True) for p in (scroll, expand)]
    conditions.append(ui.CreateAndCondition(ui.CreatePropertyCondition(item, True),
                                            ui.CreatePropertyCondition(props.IsOffscreenProperty, True)))
    cache = ui.CreateCacheRequest()
    for prop in (scroll, expand, item, props.NameProperty, props.IsEnabledProperty,
                 props.IsOffscreenProperty, props.BoundingRectangleProperty,
                 props.ControlTypeProperty, props.RuntimeIdProperty):
        cache.AddProperty(prop)
    arr = root.Element.FindAllBuildCache(4, ui.CreateOrConditionFromArray(conditions), cache)
    if not arr:
        return
    width, height = core.pyautogui.size()
    deadline = time.monotonic() + .38
    for idx in range(min(arr.Length, 1500)):
        if time.monotonic() > deadline or core.GOAL_CANCEL.is_set() or core.APP_EXIT.is_set():
            break
        try:
            el = arr.GetElement(idx)
            name = (el.CachedName or "").strip()
            if not el.CachedIsEnabled:
                continue
            off = el.CachedIsOffscreen
            if off and relevant(name, target) < 2:
                continue
            identity = tuple(el.GetCachedPropertyValue(props.RuntimeIdProperty))
            if not identity:
                continue
            ctrl = a.Control.CreateControlFromElement(el)
            if off:
                if el.GetCachedPropertyValue(item):
                    yield Path("reveal", name, identity), ctrl
                continue
            box = el.CachedBoundingRectangle
            x1, y1 = max(0, box.left), max(0, box.top)
            x2, y2 = min(width, box.right), min(height, box.bottom)
            if x2 <= x1 or y2 <= y1:
                continue
            center = (round((x1+x2)*500/width), round((y1+y2)*500/height))
            if el.GetCachedPropertyValue(scroll) and x2-x1 >= 60 and y2-y1 >= 40:
                pattern = ctrl.GetPattern(a.PatternId.ScrollPattern)
                for axis, forward, backward in (("Vertical", "down", "up"), ("Horizontal", "right", "left")):
                    if not getattr(pattern, axis+"lyScrollable"):
                        continue
                    pct = round(getattr(pattern, axis+"ScrollPercent"), 2)
                    if not 0 <= pct <= 100:
                        continue
                    for direction in ([forward] if pct < 100 else []) + ([backward] if pct > 0 else []):
                        yield Path("scroll", name or "pane", identity, direction, pct, center), ctrl
            if name and el.GetCachedPropertyValue(expand):
                state = ctrl.GetPattern(a.PatternId.ExpandCollapsePattern).ExpandCollapseState
                if state in (0, 1):
                    yield Path("expand" if state == 0 else "collapse", name, identity, center=center), ctrl
        except Exception:
            # Virtualized controls can disappear between the cache and pattern lookup.
            continue


def _active(core, hwnd, title):
    return (hwnd and not core.APP_EXIT.is_set() and not core.GOAL_CANCEL.is_set()
            and core._uia_fg_hwnd() == hwnd and core._active_window_title() == title)


def inspect(core, target, hwnd, title):
    if not _active(core, hwnd, title) or core._uia_is_hwnd_slow(hwnd):
        return []
    try:
        with core.auto.UIAutomationInitializerInThread():
            return [path for path, _ in _paths(core, target)]
    except Exception:
        return []


def perform(core, path, target, hwnd, title):
    """Resolve the same runtime ID and state again immediately before one operation."""
    if not _active(core, hwnd, title):
        return False
    a = core.auto
    try:
        with a.UIAutomationInitializerInThread():
            for current, ctrl in _paths(core, target):
                if path != current:
                    continue
                if not _active(core, hwnd, title):
                    return False
                if path.kind == "reveal":
                    result = ctrl.GetPattern(a.PatternId.ScrollItemPattern).ScrollIntoView(waitTime=0)
                elif path.kind == "scroll":
                    sc = ctrl.GetPattern(a.PatternId.ScrollPattern)
                    delta = (a.ScrollAmount.LargeIncrement if path.direction in ("down","right")
                             else a.ScrollAmount.LargeDecrement)
                    none = a.ScrollAmount.NoAmount
                    h, v = (delta, none) if path.direction in ("right","left") else (none, delta)
                    result = sc.Scroll(h, v, waitTime=0)
                else:
                    exp = ctrl.GetPattern(a.PatternId.ExpandCollapsePattern)
                    result = exp.Expand(waitTime=0) if path.kind == "expand" else exp.Collapse(waitTime=0)
                core.GOAL_CANCEL.wait(.16)
                return bool(result)
    except Exception:
        return False
    return False


def blocked(plan):
    # An unknown location is recoverable. A missing prerequisite or an
    # ambiguous final target requires a user decision.
    if plan.get("reason") in ("ambiguous", "blocked", "cancelled", "permission"):
        return True
    return bool(re.search(r"\b(ambiguous|multiple matches|which one|permission|sign in|log in|"
                          r"password|access denied|disabled|cancelled|confirmation required)\b",
                          str(plan.get("summary") or ""), re.I))


class Explorer:
    """Keep a bounded set of paths for one goal, never replaying a cached click."""
    def __init__(self, goal):
        self.goal = goal
        self.target = goal
        self.visited = set()
        self.opened = []
        self.attempts = []
        self.choices = []
        self.sweeps = {}
        self.stalled = set()
        self.hwnd = None

    def focus(self, target):
        if isinstance(target, str) and target.strip():
            self.target = target.strip()[:140]

    def observe(self, core, hwnd, title):
        self.hwnd = hwnd
        paths = inspect(core, self.target, hwnd, title)
        self.choices = self.rank(paths)
        return self.summary()

    def rank(self, paths):
        def priority(p):
            rel = relevant(p.name, self.target)
            if p.kind == "reveal":
                return 110 + rel
            if p.kind == "collapse":
                return 25
            if p.kind == "expand":
                return 85 if rel else 60 if words(p.name) in _GENERIC else 10
            bias = 3 if p.direction in ("down", "right") else 0
            key = (p.identity, p.direction)
            return 40 + rel*10 + bias - 5*self.sweeps.get(key, 0)

        available = []
        for p in paths:
            if p.kind == "collapse":
                if not self.opened or self.opened[-1] != p.identity:
                    continue
            key = (p.identity, p.direction)
            if (p.identity,p.kind,p.direction,p.percent) in self.visited or key in self.stalled:
                continue
            if p.kind == "scroll" and self.sweeps.get(key, 0) >= 4:
                continue
            available.append(p)
        return sorted(available, key=priority, reverse=True)[:18]

    def summary(self):
        return {"target": self.target, "tried": self.attempts[-10:],
                "routes": [dict(id=i, **p.describe()) for i,p in enumerate(self.choices,1)]}

    def choose(self, requested=None):
        if requested is not None:
            if type(requested) is int and 1 <= requested <= len(self.choices):
                return self.choices[requested-1]
            return None
        for path in self.choices:
            if path.kind == "expand" and not (relevant(path.name, self.target)
                                              or words(path.name) in _GENERIC):
                continue
            return path
        return None

    def attempt(self, core, hwnd, title, requested=None):
        path = self.choose(requested)
        if not path or hwnd != self.hwnd:
            return None
        self.visited.add((path.identity,path.kind,path.direction,path.percent))
        ok = perform(core, path, self.target, hwnd, title)
        if path.kind == "scroll":
            key = (path.identity, path.direction)
            self.sweeps[key] = 1 + self.sweeps.get(key, 0)
            if not ok:
                self.stalled.add(key)
        if ok and path.kind == "expand":
            self.opened.append(path.identity)
        if ok and path.kind == "collapse":
            self.opened.pop()
        record = dict(path.describe(), ok=ok)
        self.attempts.append(record)
        return record

    def fallback(self, items, width, height):
        """Custom-drawn apps can expose rows/buttons but no ScrollPattern."""
        controls = [e for e in items if e.get("cx") and e.get("cy")
                    and 0 < e["cx"] < width and 0 < e["cy"] < height]
        candidates = []
        for e in controls:
            label = words(e["name"])
            if e["type"] in ("Button", "MenuItem") and label in _GENERIC:
                if sum(words(c["name"]) == label for c in controls) == 1:
                    candidates.append((3, "click_ui_element", {"name": e["name"], "scope":"active"}))
        # Infer pane positions from aligned list items. Aim at an observed
        # middle item, never at an arbitrary point or a form control.
        rows = [e for e in controls if e["type"] in (
            "ListItem","DataItem","TreeItem","Hyperlink","MenuItem","TabItem")]
        for horizontal in (False, True):
            axis, cross = ("cx","cy") if horizontal else ("cy","cx")
            groups = {}
            for e in rows:
                groups.setdefault(e[cross] // (20 if horizontal else 72), []).append(e)
            for group in groups.values():
                group.sort(key=lambda e:e[axis])
                if len({e[axis]//15 for e in group}) < 3:
                    continue
                middle = group[len(group)//2]
                for forward in (True,False):
                    args = dict(x=round(middle["cx"]*1000/width),
                                y=round(middle["cy"]*1000/height),
                                amount=240 if horizontal == forward else -240,
                                direction="horizontal" if horizontal else "vertical")
                    score = int(forward) + max(relevant(e["name"], self.target) for e in group)
                    candidates.append((score, "scroll_screen", args))
        for _, action, args in sorted(candidates, key=lambda c:-c[0]):
            if action == "click_ui_element":
                key = ("menu", self.hwnd, words(args["name"]))
            else:
                key = ("wheel", self.hwnd, args["direction"], args["amount"],
                       args["x"]//100, args["y"]//100)
            if key not in self.visited:
                self.visited.add(key)
                self.attempts.append({"operation":action, **args})
                return action, args
        return None
