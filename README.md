# P2P地震情報 WebSocket（Home Assistant カスタム統合）

> **個人用・無保証です。** 緊急地震速報を受け取るための唯一の手段として使わないでください。
> 公式の緊急速報（携帯電話の緊急速報メール、テレビ・ラジオ）を必ず併用してください。
> Issue・Pull Request には対応しません。

[P2P地震情報](https://www.p2pquake.net/) の WebSocket API（`wss://api.p2pquake.net/v2/ws`）に常時接続し、
**緊急地震速報（警報, code 556）を受信したら、受信した JSON をそのまま `p2pquake_eew` イベントとして発火**します。
地震情報（揺れた後の震度・震源の情報, code 551）は `p2pquake_quake` イベントとして発火します。

この統合は「受信して HA のイベントにする」だけです。地域の判定や照明などの操作はしません。
それらは自分のオートメーションで行ってください。

## できること

- WebSocket への常時接続と、切断時の自動再接続
  - 待ち時間は1秒から最大60秒まで延ばす（±20%のゆらぎ付き）
  - 接続できてもすぐ切られる場合は待ち時間を延ばし続け、データを受け取れた・60秒以上つながった接続のあとで初期値に戻す
  - 障害が続く間、ログの WARNING は最初の1回だけ
- 30秒ごとの ping で切れた接続を検出し、20分間データ（ping/pong 以外）が届かない場合も接続し直す
  （本番ではピア分布 code 555 が数分おきに届くため、20分の無音は配信停止とみなす）
- 同じ情報の再配信を `id`／`_id` で取り除く（公式仕様で推奨されている処理）
  - 対象は 556 と 551 だけ（揺れた報告 561 などが大量に届いても記録が押し出されない）。記録はオプション変更での読み込み直しをまたいで残る
- JSON API（`/v2/history`）による予備の受信（本番のみ）
  - 地震時に WebSocket の配信が数分遅れた例があったための予備。WebSocket と同じ重複除去・同じ処理を通り、先に届いた方だけを発火する（画像も作る）
  - 556 は10秒ごと（速報が無ければ応答は2バイト）。551 は通常60秒ごと、新しい 551・556 を受け取ってから15分間は15秒ごと
  - 古い情報は発火しない（統合の起動より前のもの、556 は10分・551 は30分より前のもの）。
    ただし HA の起動中は、停止中・起動中に出た3分以内の緊急地震速報を発火する（起動完了の10秒後）。
    オプション変更での読み込み直し（unload から60秒以内の setup）では、その隙に出た情報も拾う。
    見送りの記録は読み込み直しをまたいで残る（起動時に見送った古い速報が、読み込み直しで発火しない）
  - REST で発火を見送った情報（古い・時刻が読めない）でも、WebSocket で届けば従来どおり発火する
  - 地震情報は、表示済みの報より古い報を REST で後から発火しない（表示が古い報に戻らない）。
    全国で共通の判定なので、別の地震の新しい報が先に届くと、取りこぼしていた古い報は REST では出さない
  - HA の再起動で重複除去の記録は消えるため、再起動の前に発火した3分以内の緊急地震速報がもう一度発火することがある。
    オートメーション側で `issue.eventId` などを永続的に記録して重複を除いてください
  - HTTP 429・5xx のときだけ待ちを伸ばす（最大60秒、Retry-After に従う）。タイムアウトなどでは周期を保つ
  - 動いている間に出た 556 が、どの経路でも間に合わず10分を過ぎてから見つかったときは、発火せずにログの WARNING に出す
  - 1分あたり最大10回（公式の上限は60回/分/IP）
- [Wolfx](https://wolfx.jp/) の緊急地震速報 WebSocket（`wss://ws-api.wolfx.jp/jma_eew`）による2本目の受信（本番のみ、オプション、既定でオン）
  - P2P地震情報のサーバーは冗長化されていないため、別の配信元からも受ける。P2P地震情報が止まったり遅れたりしても警報が届く
  - 通すのは **警報**（`isWarn`）と、警報を出した地震の **取消** だけ。予報だけの報は発火しない
  - 556 と同じ形（`earthquake`・`issue`・`areas`）に直し、`_source: wolfx` を付けて `p2pquake_eew` を発火する。
    `areas` は警報の対象地域だけ（Wolfx の `Shindo1`＝上限を `scaleTo`、`Shindo2`＝下限を `scaleFrom` に）
  - Wolfx は同じ地震の報を何十回も送るので、警報が出たときと、警報の対象地域が増えたときだけ発火する
    （P2P地震情報の 556 と同じ。オートメーションのキューをあふれさせない）
  - 取消は、Wolfx か P2P地震情報のどちらかで警報を受けた地震のものだけ、1回だけ発火する
  - 同じ地震の警報は **経路ごとに発火する**（P2P地震情報と Wolfx で報の番号が同じとは限らないため）。
    オートメーションは `issue.eventId` で1回だけ動くようにしてください
  - 接続するたびに最新の報を問い合わせる（`query_jmaeew`。切断中に出た報を拾う）。
    発表から10分（取消は30分）を過ぎた報は発火しない（ログに出す）。
    時刻は Wolfx の heartbeat の時刻で比べる。接続直後の返事以外は、Wolfx の時刻と HA の時計の両方で古いときだけ捨てる
    （どちらかの時計が狂っていても本物を捨てない）。
    Wolfx の時刻がまだ分からないときは、HA の時計で、接続直後の返事だけを確かめる
  - PLUM 法の地域（`kindCode` 19）には `arrivalTime` を付けない（Wolfx の `Time` は予測した時刻で、到達時刻ではないため）
  - 仮定震源（`isAssumption`）の M と深さは不明（-1）にする。訓練（`isTraining`）と、`Issue.Status` に「訓練」「試験」を含む電文は `test: true`
    （知らない Status は本物として通す）
  - heartbeat（約1分ごと）が5分届かなければ接続し直す
- どの経路でも5分以上受け取れないときは、「設定 → 修理」にエラーを出す（どれか1つでも戻れば消える）
- 556 を受信したら `p2pquake_eew` イベントを発火
  - HA の起動中（オートメーションの準備ができる前）に受信したものは保留し、起動完了の10秒後に発火する（受信から3分以内のもの）
- 551（地震情報）を受信したら `p2pquake_quake` イベントを発火（HA の起動中に受信したものは発火しない）
- エンティティ（センサーの状態が変わるのは接続・切断時と速報受信時だけ）
  - `binary_sensor.p2pquake_ws_connected`：接続中か
  - `binary_sensor.p2pquake_ws_rest`：JSON API で緊急地震速報を取得できているか（直近60秒以内に成功していれば on。本番のみ）
  - `binary_sensor.p2pquake_ws_wolfx_connected`：Wolfx に接続中か（本番で Wolfx をオンにしたときだけ）
  - `sensor.p2pquake_ws_last_eew`：最後に緊急地震速報を受信した時刻と概要（再起動後も保持。`source` は受信した経路、`issue_delay` は気象庁の発表から受信までの秒数）
- 画像（オプション、既定でオン。PNG、1280×800）
  - `image.p2pquake_ws_eew_map`：556 を受信するたびに、地図（対象地域を予想震度で色分け、震源）と文字の画像を作る
    - 「自宅の地域」を選ぶと、その地域の予想震度と揺れの到達予想時刻を大きく表示する（対象外ならそう表示する）
  - `image.p2pquake_ws_quake_map`：551 を受信するたびに、地図（観測された震度で細分区域を色分け、震源）と、
    最大震度・発生時刻・自宅の地域の震度・震度の大きい地域・津波の有無の画像を作る（最大震度がない情報では、発生時刻を一番上に出す）
  - 地図は対象地域と震源に合わせて拡大する
  - 地震情報の画像は、下端の約60pxに出典だけを置く（TECHO5 が「閉じる・残り時間」の帯を重ねるため）
  - 画像はイベントを発火した後で作る（作成に失敗・遅延してもイベントには影響しない。作成は0.1秒程度）
  - 地図などのファイルを読み込めないときは画像の機能だけを止め、「設定 → 修理」に警告を出す（イベントは発火し続ける）
  - 画像をオフにすると、画像とテストボタンのエンティティは登録から外れる
  - `button.p2pquake_ws_test_image`：押すと【テスト】と付いた架空の緊急地震速報の画像を `image.p2pquake_ws_eew_map` に作る。
    イベントは発火しないので、オートメーションは動かない（画面付き端末での表示確認用）。
    本物の緊急地震速報の受信から10分間は、本物の画像を残すため押しても作らない
- 接続先を本番／サンドボックス（2023年の情報を約30秒ごとに再送する動作確認用）から選べる
  - サンドボックス接続中は「設定 → 修理」に警告を出す（本物の速報が届かないため）

外部ライブラリには依存しません（HA 同梱の aiohttp と Pillow を使用）。

### データベース（recorder）への記録について

- 画像のエンティティは、HA の仕組みで5分ごとにアクセス用のトークンが変わり、そのたびに状態が記録されます（2つで1日約576件）。
  気になる場合は `configuration.yaml` で記録から外してください。
- `p2pquake_quake` イベントには観測点がすべて入るため、大きな地震では1件が数百KBになります。

```yaml
recorder:
  exclude:
    entity_globs:
      - image.p2pquake_ws_*
    event_types:
      - p2pquake_quake
```

## イベントの中身

`p2pquake_eew` のデータは、[公式仕様](https://www.p2pquake.net/develop/json_api_v2/) の EEW（code 556）そのままです。
次のキーを追加しています。

| キー | 内容 |
|---|---|
| `_received_at` | HA が受信した時刻（UTC, ISO 8601） |
| `_message_id` | 情報の識別子（WebSocket では `_id` で届く） |
| `_endpoint` | `production` または `sandbox` |
| `_source` | 受信した経路。`ws`（WebSocket）、`rest`（JSON API）または `wolfx`（Wolfx） |
| `_p2p_delay` | P2P地震情報が情報を受け付けた時刻（`time`）から HA が受信するまでの秒数（`time` が読めないときと Wolfx では無い） |
| `_issue_delay` | 気象庁の発表時刻（`issue.time`、秒まで）から HA が受信するまでの秒数（経路をまたいで比べられる。読めないときは無い） |

JSON API で届いた情報にも `_id` を付けています（WebSocket と同じ形）。
Wolfx で届いた情報の `_id` は `wolfx:<EventID>:<Serial>`（取消は末尾に `:cancel`）です。
同じ地震の古い報が後から届いた場合（経路の違いで順番が入れ替わった場合）、イベントは発火しますが、
`sensor.p2pquake_ws_last_eew` と画像は新しい報のままにします。
取消を受けた地震の警報が、その後に別の経路から届いた場合は発火しません（取消の後に照明などが動かないように）。
HA の起動中に同じ地震の警報と取消を受けた場合は、保留した警報を捨て、取消だけを起動後に発火します。

次のものも、そのまま流れてきます。オートメーション側で除外してください。

- `test: true`：訓練・試験配信
- `cancelled: true`：取消報（`earthquake` と `areas` が null）
- `_endpoint: sandbox`：サンドボックスの再送データ（`test` は false のまま届く）

`p2pquake_quake` のデータは、公式仕様の地震情報（code 551）そのままに、上のキーと次のキーを追加しています。

| キー | 内容 |
|---|---|
| `_area_scales` | 観測点を細分区域ごとにまとめた最大震度（例: `{"石狩地方中部": 20}`。震度の値は 10=1, 20=2, 30=3, 40=4, 45=5弱, 50=5強, 55=6弱, 60=6強, 70=7） |

1つの地震について、震度速報・震源に関する情報・各地の震度に関する情報など、複数回発火します。

同じ地震について、緊急地震速報は続報（`issue.serial` が増える）ごとにイベントが発火します。
1回だけ動かしたい場合は、**地域の条件を満たした後で** `earthquake.originTime` などを記録して重複を除いてください
（第1報では対象外でも、続報で対象地域に加わることがあるため）。

## オートメーションの例

地域名は気象庁の緊急地震速報の細分区域名です。`石狩地方中部` の部分を自分の地域に置き換えてください。

```yaml
triggers:
  - trigger: event
    event_type: p2pquake_eew
conditions:
  - condition: template
    value_template: >
      {{ trigger.event.data.get('_endpoint') == 'production'
         and not trigger.event.data.get('cancelled', false)
         and not trigger.event.data.get('test', false)
         and (trigger.event.data.get('areas') or [])
             | selectattr('name', 'search', '石狩地方中部') | list | count > 0 }}
actions:
  - action: light.turn_on
    target:
      entity_id: light.example
```

### 画面付き端末に画像を出す例（TECHO5 の Echo Show）

統合のオプションで「自宅の地域」を選んでおきます。画像は少し遅れて更新されるので、文字の通知を先に出し、
画像の更新を待ってから画像を出します。ESPHome の機器名（`my_display`）は自分のものに置き換えてください。
TECHO5 が画像エンティティを取得するには、事前に `esphome.<機器名>_home_assistant` で HA の URL とトークンを設定しておく必要があります。
続報で表示を更新できるよう、`mode: restart` にします（既定の `single` では、画像を待っている間に届いた続報が捨てられます）。

```yaml
mode: restart
actions:
  - action: esphome.my_display_notify
    data: {title: 緊急地震速報, message: 強い揺れに警戒, icon: "mdi:alert", chime: true, speak: "", tag: eew, seconds: 0}
  # 画像がこの速報の分に更新されるまで待つ（先に更新されていればすぐ進む）
  - wait_template: >
      {{ states.image.p2pquake_ws_eew_map.last_changed >= as_datetime(trigger.event.data._received_at) }}
    timeout: 5
    continue_on_timeout: false
  - action: esphome.my_display_notify_picture
    data: {title: "", message: "", picture: image.p2pquake_ws_eew_map, chime: false, speak: "", sound: "", tag: eew, seconds: 0}
```

地震情報を出す例（石狩地方中部で震度1以上、または全国で震度4以上のとき。10分で消える）:

```yaml
mode: restart
triggers:
  - trigger: event
    event_type: p2pquake_quake
    event_data:
      _endpoint: production
conditions:
  - condition: template
    value_template: >
      {% set s = trigger.event.data.get('_area_scales') or {} %}
      {{ (trigger.event.data.get('earthquake') or {}).get('maxScale', -1) >= 40
         or s.get('石狩地方中部', 0) >= 10 }}
actions:
  - wait_template: >
      {{ states.image.p2pquake_ws_quake_map.last_changed >= as_datetime(trigger.event.data._received_at) }}
    timeout: 10
    continue_on_timeout: false
  - action: esphome.my_display_notify_picture
    data: {title: "", message: "", picture: image.p2pquake_ws_quake_map, chime: false, speak: "", sound: "", tag: quake, seconds: 600}
```

## インストール

Home Assistant 2025.3 以降が必要です。

HACS → カスタムリポジトリに `https://github.com/Rito0312/ha-p2pquake-ws`（カテゴリ: Integration）を追加 → ダウンロード → HA を再起動 →
設定 → デバイスとサービス → 統合を追加 →「P2P地震情報 WebSocket」。

## 注意

- P2P地震情報の配信は無保証で、サーバーは冗長化されていません。障害中に出た情報は再配信されません。
- WebSocket は IP アドレスあたり2接続までです。JSON API（`/v2/history`）は60リクエスト/分/IPまでです。
- WebSocket と JSON API は同じサーバーです。サーバー自体が止まればどちらも届きません（Wolfx の受信をオンにしていれば、警報は Wolfx から届きます）。
- Wolfx は気象庁などとは関係のない非公式のプロジェクトです。[利用規約](https://wolfx.jp/en/legal/terms) を確認してから使ってください。
  緊急地震速報のデータを、第三者が独立に使えるデータ源として再配布するには、運営者の事前の許可が必要です（自分の画面や通知に使うことは対象外）。
- データ提供: [P2P地震情報](https://www.p2pquake.net/)

## 開発

```sh
pip install -r requirements_test.txt
python -m pytest tests/test_client.py tests/test_fetch_http.py -p no:homeassistant -p no:socket  # 受信部分（ローカルのサーバーを使う）
python -m pytest tests/test_integration.py tests/test_poller.py tests/test_render.py tests/test_wolfx.py  # pytest-homeassistant-custom-component が必要
```

2つのテストは別々に実行してください（HA のテスト環境が通信を禁止するため、ローカルのサーバーを使うテストが失敗します）。

## ライセンス

コードは MIT です。同梱のデータは次のとおりです。

- `assets/areas.json`：気象庁「地震情報／細分区域」の GIS データを簡略化・加工して作成。
  出典：[気象庁ホームページ](https://www.data.jma.go.jp/developer/gis.html)（[利用規約](https://www.jma.go.jp/jma/kishou/info/coment.html)）
- `assets/cities.json`：気象庁「市町村等（地震津波関係）」の GIS データの各市町村を、最も重なる細分区域に割り当てて作成。
  出典は同上
- 画像の右下に「出典: 気象庁ホームページのGISデータを加工して作成」と表示しています
- `assets/NotoSansJP.ttf`：[Noto Sans JP](https://fonts.google.com/noto/specimen/Noto+Sans+JP)（SIL Open Font License 1.1、`assets/OFL.txt`）
