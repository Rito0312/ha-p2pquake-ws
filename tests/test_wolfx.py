"""Wolfx の緊急地震速報を 556 の形に直す処理のテスト（HA 不要）.

テストのデータは Wolfx の仕様（https://wolfx.jp/en/docs/open-api/）の項目に合わせて作った架空のもの。
"""
import copy
from datetime import datetime, timedelta

from custom_components.p2pquake_ws.wolfx import (
    EVENTS_MAX,
    WolfxConverter,
    scale_code,
    to_p2p,
)

BASE = {
    "type": "jma_eew",
    "Title": "緊急地震速報（警報）",
    "EventID": "20250101120000",
    "Serial": 1,
    "AnnouncedTime": "2025/01/01 12:00:10",
    "OriginTime": "2025/01/01 12:00:00",
    "Hypocenter": "豊後水道",
    "Latitude": 33.2,
    "Longitude": 132.4,
    "Magunitude": 6.4,
    "Magnitude": 6.5,
    "Depth": 40,
    "MaxIntensity": "6弱",
    "isSea": True,
    "isTraining": False,
    "isAssumption": False,
    "isWarn": True,
    "isFinal": False,
    "isCancel": False,
    "WarnArea": [
        # Shindo1 が上限、Shindo2 が下限
        {"Chiiki": "愛媛県南予", "Shindo1": "6弱", "Shindo2": "5強", "Time": "120015",
         "Type": "警報", "Arrive": "未到達"},
        {"Chiiki": "大分県南部", "Shindo1": "5弱", "Shindo2": "4", "Time": "//////",
         "Type": "警報", "Arrive": "既に到達と予測"},
        {"Chiiki": "高知県西部", "Shindo1": "6強", "Shindo2": "不明", "Time": "120012",
         "Type": "警報", "Arrive": "主要動到達時刻の予測なし（PLUM 法による予測）"},
        {"Chiiki": "広島県南西部", "Shindo1": "4", "Shindo2": "3", "Time": "120020",
         "Type": "予報", "Arrive": "未到達"},
    ],
}


def msg(**changes):
    m = copy.deepcopy(BASE)
    m.update(changes)
    return m


def test_scale_code():
    assert scale_code("1") == 10
    assert scale_code("4") == 40
    assert scale_code("5弱") == 45
    assert scale_code("5+") == 50
    assert scale_code("6強") == 60
    assert scale_code("7") == 70
    assert scale_code("不明") == -1
    assert scale_code(None) == -1
    assert scale_code("6弱以上") == 99
    assert scale_code("over") == 99


def test_warning_is_converted_like_p2p_556():
    data = to_p2p(BASE)
    assert data["code"] == 556
    assert data["_id"] == "wolfx:20250101120000:1"
    assert data["cancelled"] is False
    assert data["test"] is False
    assert data["issue"] == {"time": "2025/01/01 12:00:10", "eventId": "20250101120000", "serial": "1"}
    hypo = data["earthquake"]["hypocenter"]
    assert hypo["name"] == "豊後水道"
    assert hypo["magnitude"] == 6.5  # 綴りの正しい Magnitude を優先
    assert hypo["depth"] == 40
    assert data["earthquake"]["originTime"] == "2025/01/01 12:00:00"
    assert data["earthquake"]["condition"] == ""
    # 予報の地域は入らない
    names = [a["name"] for a in data["areas"]]
    assert names == ["愛媛県南予", "大分県南部", "高知県西部"]
    nanyo, oita, kochi = data["areas"]
    assert (nanyo["scaleFrom"], nanyo["scaleTo"]) == (50, 55)
    assert nanyo["kindCode"] == "10"
    assert nanyo["arrivalTime"] == "2025/01/01 12:00:15"
    assert oita["kindCode"] == "11"
    assert "arrivalTime" not in oita  # "//////" は時刻なし
    assert (kochi["scaleFrom"], kochi["scaleTo"]) == (-1, 60)
    assert kochi["kindCode"] == "19"
    # PLUM 法の地域の Time は予測した時刻で、到達時刻ではないので付けない
    assert "arrivalTime" not in kochi


def test_unknown_values_and_assumed_hypocenter():
    hypo = to_p2p(msg(Magnitude=0, Magunitude=0, Depth=0))["earthquake"]["hypocenter"]
    assert hypo["magnitude"] == -1
    assert hypo["depth"] == -1
    # 仮定震源の M1.0・深さ10km は測った値ではないので不明にする
    data = to_p2p(msg(Magnitude=1.0, Magunitude=1.0, Depth=10, isAssumption=True))
    hypo = data["earthquake"]["hypocenter"]
    assert (hypo["magnitude"], hypo["depth"]) == (-1, -1)
    assert data["earthquake"]["condition"] == "仮定震源要素"
    # 有限でない数は読めないものとして扱う（例外にしない）
    hypo = to_p2p(msg(Magnitude=float("inf"), Depth=float("inf"),
                      Latitude=float("nan")))["earthquake"]["hypocenter"]
    assert (hypo["magnitude"], hypo["depth"], hypo["latitude"]) == (6.4, -1, None)
    # Magnitude が無ければ旧名の Magunitude を使う
    m = msg()
    del m["Magnitude"]
    assert to_p2p(m)["earthquake"]["hypocenter"]["magnitude"] == 6.4


def test_arrival_time_across_midnight():
    m = msg(AnnouncedTime="2025/01/01 23:59:58",
            WarnArea=[{"Chiiki": "愛媛県南予", "Shindo1": "5弱", "Shindo2": "4", "Time": "000005",
                       "Type": "警報", "Arrive": "未到達"}])
    assert to_p2p(m)["areas"][0]["arrivalTime"] == "2025/01/02 00:00:05"
    m["WarnArea"][0]["Time"] = "999999"  # 読めない時刻
    assert "arrivalTime" not in to_p2p(m)["areas"][0]


def test_sequence_passes_only_new_warnings_and_their_cancel():
    conv = WolfxConverter()
    one_area = [BASE["WarnArea"][0], BASE["WarnArea"][3]]
    # 予報だけの報は通さない
    assert conv.handle(msg(Serial=1, isWarn=False, Title="緊急地震速報（予報）", WarnArea=[])) is None
    # 警報が出たら通す
    first = conv.handle(msg(Serial=2, WarnArea=one_area))
    assert first is not None and [a["name"] for a in first["areas"]] == ["愛媛県南予"]
    # 対象地域が増えない続報は通さない
    assert conv.handle(msg(Serial=3, WarnArea=one_area)) is None
    # 対象地域が増えたら通す
    second = conv.handle(msg(Serial=4))
    assert second is not None and len(second["areas"]) == 3
    # 同じ報の再送・古い報は通さない
    assert conv.handle(msg(Serial=4)) is None
    assert conv.handle(msg(Serial=3, WarnArea=one_area)) is None
    # 取消は1回だけ通す
    cancel = conv.handle(msg(Serial=5, isCancel=True, isWarn=False, WarnArea=[]))
    assert cancel is not None
    assert cancel["cancelled"] is True and cancel["areas"] == []
    assert cancel["_id"] == "wolfx:20250101120000:5:cancel"
    assert conv.handle(msg(Serial=6, isCancel=True, isWarn=False, WarnArea=[])) is None
    # 取り消された地震の警報はもう通さない
    assert conv.handle(msg(Serial=7)) is None


def test_cancel_of_unwarned_quake_is_dropped_unless_another_source_warned():
    cancel = msg(Serial=2, isCancel=True, isWarn=False, WarnArea=[])
    assert WolfxConverter().handle(copy.deepcopy(cancel)) is None
    assert WolfxConverter(was_warned=lambda eid: False).handle(copy.deepcopy(cancel)) is None
    conv = WolfxConverter(was_warned=lambda eid: eid == "20250101120000")
    assert conv.handle(cancel)["cancelled"] is True


def test_other_messages_and_bad_data_are_ignored():
    conv = WolfxConverter()
    assert conv.handle({"type": "heartbeat", "ver": 1, "id": "x", "timestamp": "1"}) is None
    assert conv.handle({"type": "pong", "timestamp": "1"}) is None
    assert conv.handle("text") is None
    assert conv.handle(msg(EventID="")) is None
    assert conv.handle(msg(Serial="1")) is None
    assert conv.handle(msg(Serial=True)) is None
    # 型の違う中身でも例外を出さない
    weird = msg(Serial=1, WarnArea=[None, 1, {"Chiiki": 5, "Type": "警報"}, {"Type": "警報"}],
                Latitude="x", Depth=None, AnnouncedTime=None)
    data = conv.handle(weird)
    assert data is not None and data["areas"] == []
    assert data["earthquake"]["hypocenter"]["latitude"] is None


def test_warning_without_areas_is_passed_once():
    conv = WolfxConverter()
    assert conv.handle(msg(Serial=1, WarnArea=[])) is not None
    assert conv.handle(msg(Serial=2, WarnArea=[])) is None


def test_training_and_trial_messages_are_marked_as_test():
    assert WolfxConverter().handle(msg(isTraining=True))["test"] is True
    assert WolfxConverter().handle(msg(Issue={"Source": "東京", "Status": "試験"}))["test"] is True
    assert WolfxConverter().handle(msg(Issue={"Source": "東京", "Status": "通常"}))["test"] is False
    assert to_p2p(msg(isCancel=True, Issue={"Source": "大阪", "Status": "取り消し"}))["test"] is False
    assert WolfxConverter().handle(msg(Issue={"Source": "東京", "Status": "訓練"}))["test"] is True
    # 知らない Status は本物として通す（本物の警報を試験と取り違えないため）
    assert WolfxConverter().handle(msg(Issue={"Source": "東京", "Status": "参考情報"}))["test"] is False


def test_only_the_reply_right_after_connecting_is_age_checked():
    now = datetime(2025, 1, 1, 12, 0, 10)
    conv = WolfxConverter(now=lambda: now)
    # 接続直後の問い合わせへの返事が、11分前の地震の報だった → 通さない
    conv.connected()
    assert conv.handle(msg(Serial=1, AnnouncedTime="2025/01/01 11:49:09")) is None
    # その後に届く報は古さを見ない（HA の時計がずれていても本物を捨てない）
    assert conv.handle(msg(Serial=2, AnnouncedTime="2025/01/01 11:49:30",
                           WarnArea=BASE["WarnArea"][:1])) is not None
    # 接続し直した直後の返事でも、新しい報なら通す
    conv.connected()
    assert conv.handle(msg(Serial=3, AnnouncedTime="2025/01/01 12:00:05",
                           WarnArea=BASE["WarnArea"])) is not None
    # 取消は30分まで
    conv2 = WolfxConverter(was_warned=lambda eid: True,
                           now=lambda: datetime(2025, 1, 1, 12, 40, 1))
    conv2.connected()
    assert conv2.handle(msg(Serial=2, isCancel=True, isWarn=False, WarnArea=[],
                            AnnouncedTime="2025/01/01 12:09:00")) is None
    conv2.connected()
    assert conv2.handle(msg(Serial=3, isCancel=True, isWarn=False, WarnArea=[],
                            AnnouncedTime="2025/01/01 12:11:00")) is not None


def test_wolfx_clock_from_heartbeat_wins_over_wrong_local_clock():
    """HA の時計が11分進んでいても、heartbeat の時刻で判定するので本物を捨てない."""
    announced = datetime(2025, 1, 1, 12, 0, 10)
    server_ms = (announced + timedelta(seconds=3)).replace(
        tzinfo=__import__("datetime").timezone(timedelta(hours=9))).timestamp() * 1000
    conv = WolfxConverter(now=lambda: announced + timedelta(minutes=11))
    conv.connected()
    assert conv.handle({"type": "heartbeat", "ver": 1, "id": "x", "timestamp": server_ms}) is None
    assert conv.handle(msg(Serial=1)) is not None
    # 文字列の timestamp も読む。読めない値は無視する
    conv2 = WolfxConverter(now=lambda: announced + timedelta(minutes=11))
    conv2.connected()
    conv2.handle({"type": "pong", "timestamp": str(int(server_ms))})
    conv2.handle({"type": "heartbeat", "timestamp": "x"})
    assert conv2.handle(msg(Serial=1)) is not None
    # Wolfx の時刻が分からなければ HA の時計を使う
    conv3 = WolfxConverter(now=lambda: announced + timedelta(minutes=11))
    conv3.connected()
    assert conv3.handle(msg(Serial=1)) is None


def test_old_events_are_forgotten():
    conv = WolfxConverter()
    for i in range(EVENTS_MAX + 5):
        assert conv.handle(msg(EventID=f"ev{i}")) is not None
    assert len(conv._events) == EVENTS_MAX


def _ms(dt: datetime) -> float:
    from datetime import timezone

    return dt.replace(tzinfo=timezone(timedelta(hours=9))).timestamp() * 1000


def test_malformed_frames_do_not_use_up_the_after_connect_check():
    """返事より先に形の崩れた通知が届いても、返事（古い報）の古さは確かめる."""
    now = datetime(2025, 1, 1, 12, 0, 10)
    conv = WolfxConverter(now=lambda: now)
    conv.connected()
    assert conv.handle({"message": "ok"}) is None  # type の無い通知
    assert conv.handle(msg(Serial="1")) is None  # 形の崩れた jma_eew
    assert conv.handle(msg(Serial=1, AnnouncedTime="2024/12/30 08:00:00")) is None


def test_with_wolfx_clock_every_report_is_age_checked():
    """Wolfx の時刻が分かっていれば、接続直後でなくても古い報は通さない（返事が遅れて届いた場合など）."""
    now = datetime(2025, 1, 1, 12, 0, 10)
    conv = WolfxConverter(now=lambda: now + timedelta(hours=5))  # HA の時計は大きくずれている
    conv.handle({"type": "heartbeat", "timestamp": _ms(now)})
    # 新しい報が先に届き（接続直後の印を使う）、その後に古い地震の報が届いた
    conv.connected()
    assert conv.handle(msg(EventID="new", Serial=1, AnnouncedTime="2025/01/01 12:00:05")) is not None
    assert conv.handle(msg(EventID="old", Serial=1, AnnouncedTime="2024/12/31 09:00:00")) is None


def test_implausible_wolfx_timestamps_are_ignored():
    now = datetime(2025, 1, 1, 12, 0, 10)
    conv = WolfxConverter(now=lambda: now)
    conv.connected()
    # 秒で届いた値・小さすぎる値は使わない（1970年として扱うと古い報が通ってしまう）
    conv.handle({"type": "heartbeat", "timestamp": _ms(now) / 1000})
    conv.handle({"type": "heartbeat", "timestamp": "1"})
    assert conv._server_time is None
    assert conv.handle(msg(Serial=1, AnnouncedTime="2024/12/30 08:00:00")) is None


def test_report_is_kept_if_either_clock_says_it_is_fresh():
    """接続直後の返事以外は、Wolfx の時刻と HA の時計の両方で古いときだけ捨てる."""
    now = datetime(2025, 1, 1, 12, 0, 10)
    # Wolfx の時刻が11分進んでいても、HA の時計で新しければ通す
    conv = WolfxConverter(now=lambda: now)
    conv.handle({"type": "heartbeat", "timestamp": _ms(now + timedelta(minutes=11))})
    assert conv.handle(msg(Serial=1, AnnouncedTime="2025/01/01 12:00:05")) is not None
    # 両方で古ければ捨てる
    assert conv.handle(msg(EventID="old", Serial=1, AnnouncedTime="2024/12/31 09:00:00")) is None
    # 接続直後の返事は、Wolfx の時刻だけで判定する（返事は前の地震のことが多いため）
    conv.connected()
    assert conv.handle(msg(EventID="e2", Serial=1, AnnouncedTime="2025/01/01 12:00:00")) is None
