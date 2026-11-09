"""Swing store: append-only JSONL records under a flock (spec §6.2–§6.4).

One JSON object per line, of three kinds: ``plan`` (one per emitted plan: its claim flag, the
bracket ``settle`` scores, the run's LLM summary), ``outcome`` (one per settled or voided
plan; a plan settles once and is never re-settled) and ``timeout`` (best effort, written by
the run alarm). The claim rule (``claims_key_for``, §6.2): a claiming plan record owns its
``StoreKey`` within its file, so a later run with that key replays the stored plan and a
second claim for one key is never written.

Appends take an exclusive ``fcntl.flock`` on a ``.lock`` sidecar, check the claim rule inside
the lock, then write -> flush -> fsync; a torn last line (a writer killed mid-line) is first
closed with a newline. Readers skip blank, torn and unparsable lines. The SIGALRM handler
appends its ``timeout`` record with one unlocked ``os.write`` (``append_timeout_record``) and
never takes the lock. ``fcntl`` is imported inside ``SwingStore._locked`` only, so importing
this module works on Windows.

A run parses each store file once: ``SwingStore.view`` reads it into a ``StoreView`` (one
binary read cut at the last newline, split on ``"\\n"`` only), and an append through the view
re-checks the claim under the lock by parsing only the bytes written since — an unterminated
last line included, which is final under the lock — or the whole file again when it was
replaced, shrank or was rewritten in place, then adds its own record to the view.

Plan and outcome lines are written with ``ensure_ascii=False`` (Korean prose stays readable);
a lone surrogate, which UTF-8 cannot encode (in model text, or a fetched title cut inside an
emoji), is written as its JSON escape (``_record_line``), so the line stays valid UTF-8 and reads back
as the same string (final review M1).
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from tradingagents.swing import contract as C
from tradingagents.swing.quant import sessions
from tradingagents.swing.quant.sessions import KST
from tradingagents.swing.rules import SAME_LEVEL_LOOKBACK_SESSIONS

logger = logging.getLogger(__name__)

STORE_DIRNAME = "store"
STORE_FILENAME = "swing_store.jsonl"
NONREALTIME_FILENAME = "nonrealtime.jsonl"
LOCK_SUFFIX = ".lock"
RECORD_VERSION = 1
TIMEOUT_RECORD_MAX_BYTES = 4096


@dataclass(frozen=True)
class StoreKey:
    """The claim key (§6.2): replay and claims happen within one file and one variant."""

    ticker: str
    signal_date: str
    mode: str
    variant: str
    position_id: str | None = None

    def __post_init__(self) -> None:
        if self.mode not in C.MODES:
            raise ValueError(f"StoreKey.mode {self.mode!r} is not one of {C.MODES}")
        if self.variant not in C.VARIANTS:
            raise ValueError(f"StoreKey.variant {self.variant!r} is not one of {C.VARIANTS}")
        if not isinstance(self.signal_date, str) or not sessions.ISO_DATE_RE.fullmatch(self.signal_date):
            raise ValueError(f"StoreKey.signal_date {self.signal_date!r} is not YYYY-MM-DD")
        if (self.mode == C.MODE_MANAGE) != (self.position_id is not None):
            raise ValueError("StoreKey.position_id is required for manage and only for manage")

    def to_json(self) -> dict:
        return {"ticker": self.ticker, "signal_date": self.signal_date, "mode": self.mode,
                "variant": self.variant, "position_id": self.position_id}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> StoreKey:
        return cls(ticker=d["ticker"], signal_date=d["signal_date"], mode=d["mode"],
                   variant=d["variant"], position_id=d.get("position_id"))


class StoreInvariantError(RuntimeError):
    """A record that breaks a store invariant (a code bug: rc 1)."""


def operational_store_path(swing_root: Path) -> Path:
    return Path(swing_root) / STORE_DIRNAME / STORE_FILENAME


def store_path_for(swing_root: Path, flags: C.RunFlags) -> Path:
    """``--dev`` and ``--historical`` runs never touch the operational key space."""
    if flags.dev or flags.historical:
        return Path(swing_root) / STORE_DIRNAME / NONREALTIME_FILENAME
    return operational_store_path(swing_root)


def claims_key_for(payload: Mapping[str, Any]) -> bool:
    """§6.2 claim rule, from the emitted payload's own ``action``/``degraded``/``shadow``."""
    if C.ALREADY_DECIDED in (payload.get("reason_codes") or ()):
        return False
    action = payload["action"]
    if payload["mode"] == C.MODE_ENTRY:
        return (action == C.ACTION_ENTER or payload.get("shadow") is not None
                or (action == C.ACTION_NO_TRADE and not payload["degraded"]))
    if payload["mode"] == C.MODE_MANAGE:
        return (action in C.MANAGE_EXECUTABLE_ACTIONS
                or (action == C.ACTION_HOLD and not payload["degraded"]))
    raise ValueError(f"no claim rule for mode {payload['mode']!r}")


def plan_record(*, key: StoreKey, payload: Mapping[str, Any], claims_key: bool, run_id: str,
                created_at: datetime, report_path: Path | str,
                bracket_for_eval: Mapping | None = None, eval_source: str | None = None,
                pm_thesis: str = "", brief_digest: Mapping | None = None,
                llm: Mapping | None = None, pm_memo: Mapping | None = None,
                recommendations: Mapping | None = None, kr_bars: dict | None = None) -> dict:
    if eval_source is not None and eval_source not in C.EVAL_SOURCES:
        raise ValueError(f"eval_source {eval_source!r} is not one of {C.EVAL_SOURCES}")
    return {
        "type": C.RECORD_PLAN,
        "v": RECORD_VERSION,
        "key": key.to_json(),
        "claims_key": bool(claims_key),
        "run_id": run_id,
        "created_at": created_at.isoformat(),
        "plan": dict(payload),
        "bracket_for_eval": None if bracket_for_eval is None else dict(bracket_for_eval),
        "eval_source": eval_source,
        "pm_thesis": pm_thesis,
        "pm_memo": None if pm_memo is None else dict(pm_memo),
        "recommendations": None if recommendations is None else dict(recommendations),
        "brief_digest": None if brief_digest is None else dict(brief_digest),
        "report_path": str(report_path),
        "llm": dict(llm) if llm is not None else {"requests": 0, "misses": []},
        # P4B-2 (P-12): the KR-bars summary (``KrBarsResult.summary()``), None when absent
        "kr_bars": None if kr_bars is None else dict(kr_bars),
    }


def timeout_record(*, run_id: str, mode: str, ticker: str | None, at: datetime) -> dict:
    return {"type": C.RECORD_TIMEOUT, "v": RECORD_VERSION, "run_id": run_id, "mode": mode,
            "ticker": ticker, "at": at.isoformat()}


def append_timeout_record(path: Path, record: Mapping[str, Any]) -> None:
    """Signal-handler append: one ``os.write`` of ``"\\n" + line + "\\n"``, no lock, no
    O_CREAT (no store yet, no record), every error swallowed (best effort, §6.2)."""
    try:
        line = json.dumps(dict(record), ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                          allow_nan=False)
    except (TypeError, ValueError):
        return
    data = ("\n" + line + "\n").encode("utf-8")
    if len(data) > TIMEOUT_RECORD_MAX_BYTES:
        return
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND)
    except OSError:
        return
    try:
        os.write(fd, data)
    except OSError:
        pass
    finally:
        os.close(fd)


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


# The bytes a StoreView keeps from just before its offset: under the flock they must still be
# the file's, or the file was rewritten in place and is read again in full.
_VIEW_TAIL_BYTES = 4096
_LONE_SURROGATE_RE = re.compile("[\ud800-\udfff]")


def _record_line(record: Mapping[str, Any]) -> str:
    """One store line (newline included): canonical-key JSON with non-ASCII text as is, a lone
    surrogate as its ``\\uXXXX`` escape (it only occurs inside a JSON string, where the escape
    is the same string)."""
    line = json.dumps(dict(record), ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)
    return _LONE_SURROGATE_RE.sub(lambda m: f"\\u{ord(m.group()):04x}", line) + "\n"


def _plan_records(records: Iterable[dict]) -> list[dict]:
    return [r for r in records if r.get("type") == C.RECORD_PLAN]


def _outcomes(records: Iterable[dict]) -> dict[str, dict]:
    """plan_id -> the first outcome record for it."""
    out: dict[str, dict] = {}
    for r in records:
        if r.get("type") == C.RECORD_OUTCOME and r.get("plan_id") not in out:
            out[r["plan_id"]] = r
    return out


def _claimed(records: Iterable[dict], key: StoreKey) -> dict | None:
    """The first plan record that claimed ``key``, else None."""
    target = key.to_json()
    for record in records:
        if (record.get("type") == C.RECORD_PLAN and record.get("claims_key") is True
                and record.get("key") == target):
            return record
    return None


def _pending(records: list[dict]) -> list[dict]:
    """Claiming plan records with a ``bracket_for_eval`` and no outcome yet, in file order."""
    done = _outcomes(records)
    seen: set[str] = set()
    out = []
    for r in _plan_records(records):
        pid = (r.get("plan") or {}).get("plan_id")
        if (
            not r.get("claims_key")
            or r.get("bracket_for_eval") is None
            or pid in done
            or pid in seen
        ):
            continue
        seen.add(pid)
        out.append(r)
    return out


def _entry_plan(records: Iterable[dict], entry_plan_id: str) -> dict | None:
    """The first plan record whose emitted plan is the entry plan ``entry_plan_id`` (any variant);
    a record whose ``plan`` is not an object is skipped (R-06)."""
    for record in records:
        plan = record.get("plan")
        if (record.get("type") == C.RECORD_PLAN and isinstance(plan, Mapping)
                and plan.get("mode") == C.MODE_ENTRY and plan.get("plan_id") == entry_plan_id):
            return record
    return None


@dataclass
class StoreView:
    """One parse of one store file.

    ``records`` are the readable records of the file's first ``offset`` bytes in file order,
    plus every record appended through this view; ``ident`` is the file's ``(st_dev, st_ino)``
    when it was read (None if the file was absent) and ``tail`` its last ``_VIEW_TAIL_BYTES``
    bytes before ``offset``. ``offset`` is 0, just past a b"\\n", or — after a refresh under
    the flock — just past an unterminated last line that the next locked write closes. Only
    ``SwingStore.append_plan`` and ``append_outcome`` move a view forward, under the flock
    (``_refresh_locked``).
    """

    path: Path
    records: list[dict]
    offset: int
    ident: tuple[int, int] | None
    tail: bytes = b""

    def plan_records(self) -> list[dict]:
        return _plan_records(self.records)

    def outcomes(self) -> dict[str, dict]:
        """plan_id -> the first outcome record for it."""
        return _outcomes(self.records)

    def claimed(self, key: StoreKey) -> dict | None:
        """The first plan record with ``claims_key`` True and that key, else None."""
        return _claimed(self.records, key)

    def pending_for_settlement(self) -> list[dict]:
        """The same rule as ``SwingStore.pending_for_settlement``."""
        return _pending(self.records)

    def entry_plan(self, entry_plan_id: str) -> dict | None:
        """The same rule as ``SwingStore.entry_plan``."""
        return _entry_plan(self.records, entry_plan_id)


class SwingStore:
    """One store file (``swing_store.jsonl`` or ``nonrealtime.jsonl``)."""

    def __init__(self, path: Path):
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def iter_records(self) -> Iterator[dict]:
        """Every readable record in file order; blank, torn or non-object lines are skipped."""
        try:
            # errors="replace": a line torn inside a multi-byte character must not stop the read.
            with open(self._path, encoding="utf-8", errors="replace") as fh:
                yield from self._parse(fh)
        except FileNotFoundError:
            return

    def _parse(self, lines: Iterable[str]) -> Iterator[dict]:
        for lineno, line in enumerate(lines, start=1):
            text = line.strip()
            if not text:
                continue
            try:
                record = json.loads(text, parse_constant=_refuse_constant)
            except ValueError:
                logger.warning("swing store %s: skipped unreadable line %d", self._path, lineno)
                continue
            if not isinstance(record, dict):
                logger.warning("swing store %s: skipped non-object line %d", self._path, lineno)
                continue
            yield record

    def view(self) -> StoreView:
        """Read the whole file once into a ``StoreView`` (F7).

        One binary read cut at the last ``b"\\n"``, decoded with ``errors="replace"`` and split
        on ``"\\n"`` only — ``str.splitlines()`` would also cut at U+2028 inside model prose
        (``pm_thesis``). An unterminated last line waits for the refresh under the flock: out
        here it may be a concurrent locked writer's line, still half written.
        """
        try:
            with open(self._path, "rb") as fh:
                data = fh.read()
                st = os.fstat(fh.fileno())
        except FileNotFoundError:
            return StoreView(self._path, [], 0, None)
        boundary = data.rfind(b"\n") + 1
        return StoreView(
            self._path,
            self._records_of(data[:boundary]),
            boundary,
            (st.st_dev, st.st_ino),
            data[max(0, boundary - _VIEW_TAIL_BYTES):boundary],
        )

    def _records_of(self, chunk: bytes) -> list[dict]:
        """The readable records of whole lines (``chunk`` is empty or ends with b"\\n")."""
        if not chunk:
            return []
        # errors="replace": a line torn inside a multi-byte character must not stop the read.
        return list(self._parse(chunk.decode("utf-8", errors="replace").split("\n")))

    def claimed(self, key: StoreKey, *, view: StoreView | None = None) -> dict | None:
        """The first plan record that claimed ``key``, else None (read from ``view`` if given)."""
        return _claimed(self.iter_records() if view is None else view.records, key)

    def append_plan(self, record: Mapping[str, Any], *, view: StoreView | None = None) -> bool:
        """Append one plan record; False (nothing written) when it claims an already claimed key.

        With ``view`` the claim check under the lock parses only the bytes appended since the
        view was read (``_refresh_locked``), and the view then holds the new record (F7).
        """
        if record.get("type") != C.RECORD_PLAN:
            raise StoreInvariantError("append_plan writes plan records only")
        if record.get("bracket_for_eval") is not None and record.get("claims_key") is not True:
            raise StoreInvariantError("a record with bracket_for_eval must claim its key")
        key = StoreKey.from_json(record["key"])
        line = _record_line(record)
        with self._locked():
            if view is not None:
                self._refresh_locked(view)
            if record["claims_key"] and self.claimed(key, view=view) is not None:
                return False
            self._write_locked(line, view)
        return True

    def plan_records(self) -> list[dict]:
        """Every plan record, in file order (torn lines skipped by ``iter_records``)."""
        return _plan_records(self.iter_records())

    def outcomes(self) -> dict[str, dict]:
        """plan_id -> the first outcome record for it."""
        return _outcomes(self.iter_records())

    def append_outcome(self, plan_id: str, outcome: Mapping[str, Any], *,
                       view: StoreView | None = None) -> None:
        """Append one outcome under the flock; a plan settles once (never re-settled).

        Like ``append_plan``, a torn last line (a writer killed mid-line) is closed with a
        newline first, so the outcome never glues onto it and is never skipped by the reader;
        with ``view`` the "already settled" check parses only the bytes appended since.
        """
        if outcome.get("type") != C.RECORD_OUTCOME or outcome.get("plan_id") != plan_id:
            raise StoreInvariantError(f"not an outcome record for {plan_id}")
        line = _record_line(outcome)
        with self._locked():
            if view is not None:
                self._refresh_locked(view)
            done = self.outcomes() if view is None else view.outcomes()
            if plan_id in done:
                raise StoreInvariantError(f"plan {plan_id} already has an outcome")
            self._write_locked(line, view)

    def entry_plan(self, entry_plan_id: str, *, view: StoreView | None = None) -> dict | None:
        """First plan record whose emitted plan has this ``plan_id`` and mode entry (read from
        ``view`` if given, else one read of the file)."""
        return _entry_plan(self.iter_records() if view is None else view.records, entry_plan_id)

    def pending_for_settlement(self, *, view: StoreView | None = None) -> list[dict]:
        """Claiming plan records with a ``bracket_for_eval`` and no outcome yet, in file order
        (one read of the file, none with ``view``)."""
        return _pending(list(self.iter_records()) if view is None else view.records)

    def track_record(self, *, as_of: datetime, ticker: str,
                     view: StoreView | None = None) -> str:
        """The §6.4 track-record text for the brief and the PM (one read, none with ``view``)."""
        records = list(self.iter_records()) if view is None else view.records
        return render_track_record(_plan_records(records), _outcomes(records), as_of=as_of,
                                   ticker=ticker)

    def prior_entry_plans(self, *, ticker: str, variant: str, signal_date: str,
                          as_of: datetime, view: StoreView | None = None) -> list[dict]:
        """The §6.4 same-level retry rows (``prior_entry_plans``; one read, none with ``view``)."""
        records = list(self.iter_records()) if view is None else view.records
        return prior_entry_plans(records, ticker=ticker, variant=variant,
                                 signal_date=signal_date, as_of=as_of)

    def _tail_is_torn(self) -> bool:
        """True when the file does not end with a newline (a torn last line)."""
        try:
            with open(self._path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                if fh.tell() == 0:
                    return False
                fh.seek(-1, os.SEEK_END)
                return fh.read(1) != b"\n"
        except FileNotFoundError:
            return False

    def _refresh_locked(self, view: StoreView) -> None:
        """Bring ``view`` to the file's current end; called only while ``_locked()`` is held.

        Only the bytes after ``view.offset`` are parsed. The file is read again in full when it
        is another file (another ``(st_dev, st_ino)``), shorter than ``view.offset``, or
        rewritten in place (its bytes just before ``view.offset`` are no longer
        ``view.tail``); a missing file empties the view. Under the flock no locked writer is
        mid-line, so an unterminated last line is final: it is parsed (P1's text-mode read
        parses it too) and ``offset`` moves past it; the next locked write closes it.
        """
        if Path(view.path) != self._path:
            raise StoreInvariantError(f"a view of {view.path} cannot check {self._path}")
        try:
            with open(self._path, "rb") as fh:
                st = os.fstat(fh.fileno())
                ident = (st.st_dev, st.st_ino)
                fh.seek(view.offset - len(view.tail))
                if (
                    ident != view.ident
                    or st.st_size < view.offset
                    or fh.read(len(view.tail)) != view.tail
                ):
                    view.records, view.offset, view.ident, view.tail = [], 0, ident, b""
                    fh.seek(0)
                chunk = fh.read()
        except FileNotFoundError:
            view.records, view.offset, view.ident, view.tail = [], 0, None, b""
            return
        if not chunk:
            return
        consumed = chunk.rfind(b"\n") + 1
        view.records.extend(self._records_of(chunk[:consumed]))
        if chunk[consumed:].strip():
            view.records.extend(self._records_of(chunk[consumed:] + b"\n"))
        view.offset += len(chunk)
        view.tail = (view.tail + chunk[-_VIEW_TAIL_BYTES:])[-_VIEW_TAIL_BYTES:]

    def _write_locked(self, line: str, view: StoreView | None) -> None:
        """Write one record line under the held flock: a torn last line is closed with a
        newline first, then write -> flush -> fsync; ``view`` (refreshed to the end of the
        file under this flock) then holds the record exactly as a re-read would parse it and
        ends at the new end of the file."""
        if self._tail_is_torn():
            line = "\n" + line
        with open(self._path, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
            st = os.fstat(fh.fileno())
        if view is not None:
            written = line.encode("utf-8")
            view.records.append(json.loads(line))
            view.offset, view.ident = st.st_size, (st.st_dev, st.st_ino)
            view.tail = (view.tail + written[-_VIEW_TAIL_BYTES:])[-_VIEW_TAIL_BYTES:]

    @contextmanager
    def _locked(self) -> Iterator[None]:
        import fcntl  # POSIX only; the runner refuses non-POSIX platforms first (§2.8 step 0)

        self._path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(self._path) + LOCK_SUFFIX, "a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


(
    _TARGET,
    _STOP,
    _GAP_STOP,
    _TIME_STOP,
    _EXIT_BEFORE,
    _INVALIDATION,
    _NO_FILL,
    _CANCEL_UP,
    _CANCEL_DOWN,
    _VOID,
) = C.EXIT_CLASSES
UNFILLED_EXIT_CLASSES = (_NO_FILL, _CANCEL_UP, _CANCEL_DOWN)
TRACK_RECORD_EVAL_SOURCES = (C.EVAL_ENTER, C.EVAL_SHADOW)
TRACK_RECORD_TICKER_LAST = 3


def outcome_record(
    *,
    plan_id: str,
    result: Mapping[str, Any],
    settle_run_id: str,
    as_of: datetime,
    created_at: datetime,
) -> dict:
    """§6.2 outcome record: one per settled (or voided) plan, append-only."""
    return {
        "type": C.RECORD_OUTCOME,
        "v": RECORD_VERSION,
        "plan_id": plan_id,
        "settle_run_id": settle_run_id,
        "as_of": as_of.isoformat(),
        "created_at": created_at.isoformat(),
        "result": dict(result),
    }


def _settled(
    plans: list[dict], outcomes: Mapping[str, dict], *, variant: str, as_of_date: date
) -> list[tuple]:
    rows = []
    for rec in plans:
        if (rec.get("key") or {}).get("variant") != variant or not rec.get("claims_key"):
            continue
        if (
            rec.get("eval_source") not in TRACK_RECORD_EVAL_SOURCES
            or rec.get("bracket_for_eval") is None
        ):
            continue
        out = outcomes.get((rec.get("plan") or {}).get("plan_id"))
        if out is None:
            continue
        res = out.get("result") or {}
        exit_date = res.get("exit_date")
        if (
            res.get("status") != C.SIM_SETTLED
            or not exit_date
            or date.fromisoformat(exit_date) > as_of_date
        ):
            continue
        rows.append((rec, res))
    return rows


def _r(res: Mapping[str, Any]) -> Decimal:
    """Planned R as an exact decimal (settle stores it rounded to 4 dp), never a binary float."""
    return Decimal(str(res.get("planned_r") or 0)) + 0


def _signed_r(x: Decimal) -> str:
    return f"{(x + 0).quantize(Decimal('0.01'), ROUND_HALF_UP):+}R"


def _percent(part: int, whole: int) -> str:
    return f"{(Decimal(100 * part) / Decimal(whole)).quantize(Decimal(1), ROUND_HALF_UP)}%"


def _setup_line(kind: str, rows: list[tuple], *, with_executed: bool) -> str:
    sub = [(rec, res) for rec, res in rows if rec["bracket_for_eval"].get("setup") == kind]
    n = len(sub)
    if n == 0:
        return f"- {kind}: n=0 settled"
    filled = [res for _, res in sub if res.get("exit_class") not in UNFILLED_EXIT_CLASSES]
    head = f"- {kind}: n={n} settled ({len(filled)} filled"
    if with_executed:
        head += f", {sum(1 for rec, _ in sub if rec.get('eval_source') == C.EVAL_ENTER)} executed"
    head += ")"
    per_plan = _signed_r(sum((_r(res) for _, res in sub), Decimal(0)) / n)
    ambiguous = sum(1 for _, res in sub if res.get("ambiguous"))
    if not filled:
        return (
            f"{head} — win n/a, expectancy n/a per filled plan, {per_plan} per plan, "
            f"time-stop n/a, ambiguous {ambiguous}"
        )
    nf = len(filled)
    win = _percent(sum(1 for res in filled if _r(res) > 0), nf)
    per_filled = _signed_r(sum((_r(res) for res in filled), Decimal(0)) / nf)
    time_stop = _percent(sum(1 for res in filled if res.get("exit_class") == _TIME_STOP), nf)
    return (
        f"{head} — win {win}, expectancy {per_filled} per filled plan, {per_plan} per plan, "
        f"time-stop {time_stop}, ambiguous {ambiguous}"
    )


_LEVEL_FIELD = {C.ENTRY_BUY_STOP_LIMIT: "trigger_price", C.ENTRY_LIMIT: "limit_price"}


def _prior_outcome(rec: Mapping[str, Any], out: Mapping[str, Any] | None, *,
                   as_of: datetime) -> dict | None:
    """What was known of a taken plan's result by ``as_of``; None for a counterfactual.

    A settled result counts once its ``exit_date`` is on or before ``as_of``'s KST date (the
    track record's rule); a void once its outcome record's ``as_of`` is on or before tonight's
    (a void is decided ten weekdays after the window, so a later one is look-ahead in a
    historical run); anything else is pending.
    """
    if rec.get("eval_source") not in TRACK_RECORD_EVAL_SOURCES:
        return None
    pending = {"status": C.SIM_PENDING}
    if out is None:
        return pending
    res = out["result"]
    status = res.get("status")
    if status == C.SIM_SETTLED:
        exit_date = res.get("exit_date")
        if not exit_date or date.fromisoformat(exit_date) > as_of.astimezone(KST).date():
            return pending
        return {"status": C.SIM_SETTLED, "exit_class": res.get("exit_class"),
                "r": _signed_r(_r(res)), "sessions_held": res.get("sessions_held") or 0}
    if status == C.SIM_VOID and datetime.fromisoformat(out["as_of"]) <= as_of:
        return {"status": C.SIM_VOID}
    return pending


def _prior_row(rec: Mapping[str, Any], outcomes: Mapping[str, dict], *, ticker: str,
               variant: str, signal: date, as_of: datetime) -> dict | None:
    """One same-level retry row, or None when the record is not an earlier scored entry plan."""
    key = rec["key"]
    if (key["mode"] != C.MODE_ENTRY or key["ticker"] != ticker or key["variant"] != variant
            or not rec.get("claims_key") or rec.get("bracket_for_eval") is None):
        return None
    lag = sessions.weekdays_between(date.fromisoformat(key["signal_date"]), signal)
    if not 1 <= lag <= SAME_LEVEL_LOOKBACK_SESSIONS:
        return None
    plan, bracket = rec["plan"], rec["bracket_for_eval"]
    entry = bracket["entry"]
    kind = entry["kind"]
    if kind not in _LEVEL_FIELD:
        raise ValueError(f"entry kind {kind!r} is not one of {C.ENTRY_KINDS}")
    return {
        "signal_date": key["signal_date"],
        "action": plan["action"],
        "shadow": plan.get("shadow") is not None,
        "decided_by": plan["decided_by"],
        "reason_codes": list(plan.get("reason_codes") or ()),
        "eval_source": rec.get("eval_source"),
        "bracket_id": bracket["bracket_id"],
        "setup": bracket["setup"],
        "entry_kind": kind,
        "level": entry[_LEVEL_FIELD[kind]],
        "outcome": _prior_outcome(rec, outcomes.get(plan["plan_id"]), as_of=as_of),
    }


def prior_entry_plans(records: Iterable[Mapping[str, Any]], *, ticker: str, variant: str,
                      signal_date: str, as_of: datetime) -> list[dict]:
    """§6.4 same-level retry rows: this ticker's and variant's earlier claimed entry plans with
    a scored bracket, signal sessions 1 to ``SAME_LEVEL_LOOKBACK_SESSIONS`` weekdays
    before ``signal_date``, newest first; the brief keeps those near tonight's levels.

    A record it cannot read (its key, dates, bracket entry or outcome) is skipped, so a
    malformed line never raises out of the entry run.
    """
    records = list(records)
    outcomes = _outcomes(records)
    signal = date.fromisoformat(signal_date)
    rows = []
    for rec in _plan_records(records):
        try:
            row = _prior_row(rec, outcomes, ticker=ticker, variant=variant, signal=signal,
                             as_of=as_of)
        except (AttributeError, KeyError, TypeError, ValueError):
            logger.warning("swing store: skipped an unreadable plan record for the retry history")
            continue
        if row is not None:
            rows.append(row)
    return sorted(rows, key=lambda row: row["signal_date"], reverse=True)


def render_track_record(
    plans: list[dict], outcomes: Mapping[str, dict], *, as_of: datetime, ticker: str
) -> str:
    """§6.4 text: standard ENTER/SHADOW claims settled by ``as_of``; quant-only separately."""
    as_of_date = as_of.astimezone(KST).date()
    standard = _settled(plans, outcomes, variant=C.VARIANT_STANDARD, as_of_date=as_of_date)
    baseline = _settled(plans, outcomes, variant=C.VARIANT_QUANT_ONLY, as_of_date=as_of_date)
    lines = [
        "SWING TRACK RECORD (code-computed from simulated plan outcomes settled by "
        f"{as_of_date.isoformat()}; small samples are noise):"
    ]
    lines += [_setup_line(kind, standard, with_executed=True) for kind in C.SETUP_KINDS]
    mine = sorted(
        (x for x in standard if x[0]["key"]["ticker"] == ticker),
        key=lambda x: (x[0]["key"]["signal_date"], x[1]["exit_date"]),
        reverse=True,
    )
    items = [
        f"{rec['key']['signal_date']} {rec['bracket_for_eval'].get('setup')} "
        f"{rec['bracket_for_eval'].get('bracket_id')} {res.get('exit_class')} "
        f"{_signed_r(_r(res))} in {res.get('sessions_held') or 0} sessions"
        for rec, res in mine[:TRACK_RECORD_TICKER_LAST]
    ]
    lines.append(
        f"- This ticker, last {TRACK_RECORD_TICKER_LAST}: "
        + ("; ".join(items) if items else "none")
    )
    lines.append("QUANT-ONLY BASELINE (same rules, no LLM review; not decisions of this desk):")
    lines += [_setup_line(kind, baseline, with_executed=False) for kind in C.SETUP_KINDS]
    return "\n".join(lines)
