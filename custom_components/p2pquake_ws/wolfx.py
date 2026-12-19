"""Wolfx の緊急地震速報（jma_eew）を、P2P地震情報の 556 と同じ形に直す（Home Assistant 非依存）.

P2P地震情報の WebSocket は1か所だけで冗長化されていないため、2本目の受信経路として使う。
Wolfx は予報も警報も送ってくるが、ここで通すのは **警報** と、警報を出した地震の **取消** だけ。
予報だけの報（isWarn が false）は捨てる。

Wolfx は同じ地震の報（Serial）を1秒ほどおきに何十回も送る。警報が出た後の報はすべて isWarn が
true なので、そのまま全部を発火するとオートメーション（mode: queued）があふれ、取消が落ちる
おそれがある。P2P地震情報の 556 と同じく、警報が出たとき・警報の対象地域が増えたときだけ通す。

仕様: https://wolfx.jp/en/docs/open-api/ （WarnArea の Shindo1 が上限、Shindo2 が下限）
"""
from __future__ import annotations

import logging
import math
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

_LOGGER = logging.getLogger(__name__)

WOLFX_EEW_URL = "wss://ws-api.wolfx.jp/jma_eew"
# heartbeat が約1分ごとに届くので、これだけ何も届かなければ接続し直す
WOLFX_STALL_TIMEOUT = 5 * 60.0
# 覚えておく地震の数（取消の判定・対象地域の比較・古い報の除外に使う）
EVENTS_MAX = 50
# これより前に発表された報は通さない。Wolfx の時刻（heartbeat）が分かっていればすべての報で、
# 分からなければ接続直後の問い合わせへの返事だけで見る（HA の時計のずれで本物を捨てないため）
WARNING_MAX_AGE = 10 * 60.0
# 捨てた報がこれより古ければ、問い合わせへのふつうの返事（前の地震）とみなしてログを INFO にする
OLD_REPLY_AGE = 60 * 60.0
# heartbeat の timestamp として受け付ける範囲（UNIX 時刻のミリ秒。2001年〜2096年）
SERVER_MS_MIN = 1e12
SERVER_MS_MAX = 4e12
CANCEL_MAX_AGE = 30 * 60.0
# 接続直後に送ると、Wolfx が最新の報を1件送ってくる（切断中に出た報を拾うため）
QUERY_LATEST = "query_jmaeew"
# Issue.Status にこの語を含む報（「訓練」「試験」）は試験として扱う。知らない値は本物として通す
TEST_STATUS_WORDS = ("訓練", "試験")
_JST = timezone(timedelta(hours=9))

# P2P地震情報の震度の値（10=震度1 … 70=震度7、-1=不明、99=〇〇以上）
SCALE_CODES = {
    "0": 0,
    "1": 10,
    "2": 20,
    "3": 30,
    "4": 40,
    "5弱": 45,
    "5-": 45,
    "5強": 50,
    "5+": 50,
    "6弱": 55,
    "6-": 55,
    "6強": 60,
    "6+": 60,
    "7": 70,
}
OVER_WORDS = ("以上", "over", "Over", "OVER")
# P2P地震情報の kindCode（10: 未到達と予測、11: 既に到達と予測、19: 到達予想なし（PLUM 法））
KIND_NOT_YET = "10"
KIND_ARRIVED = "11"
KIND_PLUM = "19"
_TIME_RE = re.compile(r"^\d{6}$")
_FMT = "%Y/%m/%d %H:%M:%S"


def scale_code(value: Any) -> int:
    """震度の文字（`5弱` など）を P2P地震情報の値に。読めなければ -1、`以上` は 99."""
    if not isinstance(value, str):
        return -1
    text = value.strip()
    if any(word in text for word in OVER_WORDS):
        return 99
    return SCALE_CODES.get(text, -1)


def _kind_code(arrive: Any) -> str:
    text = arrive if isinstance(arrive, str) else ""
    if "既に到達" in text:
        return KIND_ARRIVED
    if "PLUM" in text or "予測なし" in text:
        return KIND_PLUM
    return KIND_NOT_YET


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip(), _FMT)
    except ValueError:
        return None


def _arrival_time(hhmmss: Any, announced: datetime | None) -> str | None:
    """`HHMMSS`（日本時間）を発表日の `YYYY/MM/DD HH:MM:SS` に。日付の変わり目もまたぐ."""
    if announced is None or not isinstance(hhmmss, str) or not _TIME_RE.match(hhmmss):
        return None
    h, m, s = int(hhmmss[:2]), int(hhmmss[2:4]), int(hhmmss[4:])
    if h > 23 or m > 59 or s > 59:
        return None
    t = announced.replace(hour=h, minute=m, second=s)
    if t - announced > timedelta(hours=12):
        t -= timedelta(days=1)
    elif announced - t > timedelta(hours=12):
        t += timedelta(days=1)
    return t.strftime(_FMT)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _is_test(msg: dict[str, Any]) -> bool:
    """訓練（isTraining）と、Issue.Status が訓練・試験の電文を試験として扱う.

    知らない Status は本物として通す（本物の警報を試験と取り違えて捨てるほうが危ないため）。
    """
    if msg.get("isTraining") is True:
        return True
    issue = msg.get("Issue")
    status = issue.get("Status") if isinstance(issue, dict) else None
    return isinstance(status, str) and any(word in status for word in TEST_STATUS_WORDS)


def _server_ms(value: Any) -> float | None:
    """heartbeat・pong の timestamp（UNIX 時刻のミリ秒。数値または文字列）を読む."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    number = _number(value)
    if number is None or not SERVER_MS_MIN <= number <= SERVER_MS_MAX:
        return None  # 秒で届いた・壊れた値は使わない（時刻が1970年などになって古い報が通るのを防ぐ）
    return number


def _warn_areas(msg: dict[str, Any]) -> list[dict[str, Any]]:
    """WarnArea のうち警報の地域だけを、P2P地震情報の areas の形にする."""
    announced = _parse(msg.get("AnnouncedTime"))
    raw = msg.get("WarnArea")
    areas: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or item.get("Type") != "警報":
            continue
        name = item.get("Chiiki")
        if not isinstance(name, str) or not name:
            continue
        kind = _kind_code(item.get("Arrive"))
        area: dict[str, Any] = {
            "pref": "",
            "name": name,
            # Wolfx は Shindo1 が上限、Shindo2 が下限（公式の説明）
            "scaleFrom": scale_code(item.get("Shindo2")),
            "scaleTo": scale_code(item.get("Shindo1")),
            "kindCode": kind,
        }
        # PLUM 法の地域の Time は「その震度を最初に予測した時刻」で、揺れの到達時刻ではない。
        # P2P地震情報の 556 も PLUM 法の地域には到達時刻を付けないので、付けない
        if kind != KIND_PLUM and (arrival := _arrival_time(item.get("Time"), announced)) is not None:
            area["arrivalTime"] = arrival
        areas.append(area)
    return areas


def to_p2p(msg: dict[str, Any], areas: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Wolfx の報を P2P地震情報の 556 の形にする（判定はしない）."""
    event_id = str(msg.get("EventID") or "")
    serial = msg.get("Serial")
    cancelled = msg.get("isCancel") is True
    magnitude = _number(msg.get("Magnitude"))
    if magnitude is None:
        magnitude = _number(msg.get("Magunitude"))
    depth = _number(msg.get("Depth"))
    if msg.get("isAssumption") is True:
        # 仮定震源（PLUM 法・レベル法）の M1.0・深さ10km は測った値ではない（Wolfx の説明）
        magnitude = depth = None
    hypocenter: dict[str, Any] = {
        "name": str(msg.get("Hypocenter") or ""),
        "reduceName": str(msg.get("Hypocenter") or ""),
        "latitude": _number(msg.get("Latitude")),
        "longitude": _number(msg.get("Longitude")),
        # 0 は不明（Wolfx の説明）。P2P地震情報は不明を -1 で表す
        "depth": int(depth) if depth is not None and depth > 0 else -1,
        "magnitude": magnitude if magnitude is not None and magnitude > 0 else -1,
    }
    suffix = ":cancel" if cancelled else ""
    return {
        "code": 556,
        "_id": f"wolfx:{event_id}:{serial}{suffix}",
        "cancelled": cancelled,
        "test": _is_test(msg),
        "earthquake": {
            "originTime": str(msg.get("OriginTime") or ""),
            "arrivalTime": str(msg.get("OriginTime") or ""),
            "condition": "仮定震源要素" if msg.get("isAssumption") is True else "",
            "hypocenter": hypocenter,
        },
        "issue": {
            "time": str(msg.get("AnnouncedTime") or ""),
            "eventId": event_id,
            "serial": str(serial) if serial is not None else "",
        },
        "areas": [] if cancelled else (areas if areas is not None else _warn_areas(msg)),
    }


class WolfxConverter:
    """Wolfx の報を受け取り、発火すべきものだけを P2P地震情報の形で返す.

    was_warned(event_id) は、ほかの経路（P2P地震情報）でその地震の警報を受け取っていれば True を返す。
    取消を通すかどうかの判定に使う（警報を出していない地震の取消は通さない）。
    """

    def __init__(
        self,
        was_warned: Callable[[str], bool] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._was_warned = was_warned
        # 日本時間の今の時刻（tzinfo なし）。Wolfx の時刻（heartbeat）が分からないときに使う。
        # None なら HA の時計は使わない
        self._now = now
        # 接続した直後か（次に届く jma_eew は問い合わせへの返事なので、古さを確かめる）
        self._after_connect = False
        # Wolfx のサーバーの時刻（heartbeat・pong の timestamp）と、それを受けたときの monotonic
        self._server_time: tuple[float, float] | None = None
        # EventID → {"serial": 最後に見た Serial, "warned": 警報を通した, "areas": 通した警報の地域名,
        #            "done": 取消を通した}
        self._events: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def connected(self) -> None:
        """接続するたびに呼ぶ（このあと届く最初の jma_eew の古さを確かめる）."""
        self._after_connect = True

    def _current_time(self) -> datetime | None:
        """日本時間の今の時刻。Wolfx の時刻を優先し（HA の時計のずれに左右されない）、無ければ HA の時計."""
        if self._server_time is not None:
            server_ms, received = self._server_time
            seconds = server_ms / 1000 + (time.monotonic() - received)
            return datetime.fromtimestamp(seconds, _JST).replace(tzinfo=None)
        return self._now() if self._now is not None else None

    def _state(self, event_id: str) -> dict[str, Any]:
        state = self._events.get(event_id)
        if state is None:
            state = {"serial": None, "warned": False, "areas": set(), "done": False}
            self._events[event_id] = state
            while len(self._events) > EVENTS_MAX:
                self._events.popitem(last=False)
        else:
            self._events.move_to_end(event_id)
        return state

    def _too_old(self, msg: dict[str, Any], after_connect: bool = True) -> bool:
        """発表から時間がたちすぎた報か（時刻が読めなければ通す）.

        接続直後の返事以外は、Wolfx の時刻と HA の時計の **両方** で古いときだけ捨てる
        （どちらかの時計が狂っていても、いま出た本物の警報を捨てないため）。
        """
        now = self._current_time()
        announced = _parse(msg.get("AnnouncedTime"))
        if now is None or announced is None:
            return False
        limit = CANCEL_MAX_AGE if msg.get("isCancel") is True else WARNING_MAX_AGE
        age = (now - announced).total_seconds()
        if (
            not after_connect
            and age > limit
            and self._now is not None
            and (self._now() - announced).total_seconds() <= limit
        ):
            return False
        if age > limit:
            # 1時間を超えるのは、接続直後の問い合わせへのふつうの返事（前の地震）。それ以外は時計の異常も疑う
            level = logging.INFO if age > OLD_REPLY_AGE else logging.WARNING
            _LOGGER.log(
                level,
                "Wolfx: 発表から %.0f 秒たった報のため発火しません（%s 第%s報）",
                age,
                msg.get("EventID"),
                msg.get("Serial"),
            )
            return True
        return False

    def handle(self, msg: Any) -> dict[str, Any] | None:
        """発火すべき報なら P2P地震情報の 556 の形で返す。それ以外は None."""
        if not isinstance(msg, dict):
            return None
        if msg.get("type") in ("heartbeat", "pong"):
            if (server_ms := _server_ms(msg.get("timestamp"))) is not None:
                self._server_time = (server_ms, time.monotonic())
            return None
        if msg.get("type") != "jma_eew":
            return None  # type の無い・知らない通知は報として扱わない
        event_id = msg.get("EventID")
        serial = msg.get("Serial")
        if not isinstance(event_id, str) or not event_id:
            return None
        if isinstance(serial, bool) or not isinstance(serial, int):
            return None
        # 「接続直後」の印は、形の正しい報を受けたときだけ使い切る
        after_connect, self._after_connect = self._after_connect, False
        state = self._state(event_id)
        last = state["serial"]
        if last is not None and serial <= last:
            return None  # 同じ報の再送か、古い報が後から届いた
        state["serial"] = serial
        if (after_connect or self._server_time is not None) and self._too_old(msg, after_connect):
            return None

        if msg.get("isCancel") is True:
            warned = state["warned"] or (
                self._was_warned is not None and self._was_warned(event_id)
            )
            if not warned or state["done"]:
                return None
            state["done"] = True
            return to_p2p(msg)

        if msg.get("isWarn") is not True or state["done"]:
            return None
        areas = _warn_areas(msg)
        names = {a["name"] for a in areas}
        if state["warned"] and names <= state["areas"]:
            return None  # 警報の対象地域が増えていない（P2P地震情報の 556 と同じく通さない）
        state["warned"] = True
        state["areas"] |= names
        return to_p2p(msg, areas)
