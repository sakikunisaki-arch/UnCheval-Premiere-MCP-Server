# 使っている Premiere の API と、その根拠

2026-12-29 に、Adobe の公式資料で名前・引数・対応版を確かめました。
対応する Premiere は v26.5 以降ですが、使う API は 25.6 の時点であったものだけに絞っています。
「25.6 の時点」は、公式資料の [2025-11-07 の版](https://github.com/AdobeDocs/uxp-premiere-pro/commit/33a4af6352)に載っていることで判断しています。

## 使っている API

どれも、資料では Premiere 25.0〜25.6 から使えると書かれているものです。

| 用途 | API | 資料 |
| :--- | :--- | :--- |
| プロジェクト | `Project.getActiveProject` `guid` `name` `getRootItem` `getSequences` `getActiveSequence` `createSequenceFromMedia` `lockedAccess` `executeTransaction` | [Project](https://developer.adobe.com/premiere-pro/uxp/ppro_reference/classes/project) |
| 素材 | `ClipProjectItem.cast` `getContentType` `getMediaFilePath` `isOffline` `getFootageInterpretation` `getMedia` `getInPoint` `getOutPoint`（読むだけ） | [ClipProjectItem](https://developer.adobe.com/premiere-pro/uxp/ppro_reference/classes/clipprojectitem) |
| 素材の開始と尺 | `Media.start` `Media.duration` | [Media](https://developer.adobe.com/premiere-pro/uxp/ppro_reference/classes/media) |
| 解像度・DF/NDF・音声 | `Metadata.getXMPMetadata` | [Metadata](https://developer.adobe.com/premiere-pro/uxp/ppro_reference/classes/metadata)、[XMP の定義](https://developer.adobe.com/xmp/docs/xmp-namespaces/xmp-dm/) |
| シーケンス | `getTimebase` `getVideoTrack` `getAudioTrack` `getEndTime` `getZeroPoint` `getSequenceVideoTimeDisplayFormat` ほか | [Sequence](https://developer.adobe.com/premiere-pro/uxp/ppro_reference/classes/sequence) |
| 配置と削除 | `SequenceEditor.getEditor` `createOverwriteItemAction` `createRemoveItemsAction` | [SequenceEditor](https://developer.adobe.com/premiere-pro/uxp/ppro_reference/classes/sequenceeditor) |
| 配置後のクリップ | `createSetInPointAction` `createSetOutPointAction` `createMoveAction` `createSetDisabledAction` と、位置・区間・無効状態の読み取り | [VideoClipTrackItem](https://developer.adobe.com/premiere-pro/uxp/ppro_reference/classes/videocliptrackitem)、[AudioClipTrackItem](https://developer.adobe.com/premiere-pro/uxp/ppro_reference/classes/audiocliptrackitem) |
| 選択 | `TrackItemSelection.createEmptySelection` `addItem` | [TrackItemSelection](https://developer.adobe.com/premiere-pro/uxp/ppro_reference/classes/trackitemselection) |
| マーカー | `Markers.getMarkers` `createAddMarkerAction` | [Markers](https://developer.adobe.com/premiere-pro/uxp/ppro_reference/classes/markers) |
| 時刻 | `TickTime.createWithTicks` `ticks`（どちらも文字列） | [TickTime](https://developer.adobe.com/premiere-pro/uxp/ppro_reference/classes/ticktime) |

`Marker.MARKER_TYPE_COMMENT` と `TickTime.TIME_ZERO` は、25.6 の時点の API 一覧には載っていません。[同じ時期の Adobe 公式サンプル](https://github.com/AdobeDocs/uxp-premiere-pro-samples/blob/573ab3845013/sample-panels/premiere-api/html/src/markers.ts)で使われているため、使っています。

## 取れないもの

25.6 の API には、素材の解像度・DF/NDF・音声の形式を直接返すものがありません。素材ファイルに埋め込まれた情報（XMP）にあれば返し、なければ「取得不可」と返します。推測で埋めることはしません。
映像と音声のリンク状態も読めないため、手順書で目視の確認にしています。

実機（Mac v26.5.4）では、In/Out 点を付けていない素材の `getInPoint` と `getOutPoint` が、どちらも `-101606400000000000` ticks（-400000 秒）を返しました。公式資料に説明はなく、「点が付いていない」ことを表す値と考え、`premiere_list_media` では「未設定」と返します。

同じ実機では、`createMoveAction` でクリップの前後を入れ替えても、`getTrackItems` が返す一覧の順は変わりませんでした。`Sequence.getEndTime` は、一覧の最後のクリップの終わりを返しました。そのため、実際の終わりより短い値になることがあります（0.1.4 で 1 回、[結果表](実機確認結果.md)の「不合格の記録」）。公式資料に説明はありません。0.1.5 からは、前後を入れ替えないようにし、一覧の順が時間の順と違えば照合を不合格にします。

## 分かっている不具合の報告

利用者による報告で、Adobe の公式な発表ではありません。実機で確かめる必要があります。

| 報告 | この PoC への影響と対応 |
| :--- | :--- |
| v26.2 で、映像クリップの `createSetInPointAction` の結果が、**保存して開き直すと元に戻る**（音声は戻らない）：[報告](https://community.adobe.com/bug-reports-728/trackitem-createsetinpointaction-does-not-persist-across-save-reopen-for-video-tracks-in-uxp-in-points-revert-to-the-source-clip-s-original-in-point-audio-trackitems-unaffected-regression-in-26-2-1624188) | Mac の v26.5.4 では起きていません。保存して Premiere を起動し直した後、フレーム単位の照合（手順 6 の `reopen`）で、3 カットのイン点が保存前と同じでした（2026-12-31、パネル 0.1.3）。ほかの版では未確認です。別の方法へは自動で切り替えません |
| In 点を変えると、クリップの開始位置も一緒に動く版がある：[質問](https://community.adobe.com/questions-729/uxp-premiere-pro-how-to-slip-edit-a-videocliptrackitem-razor-blade-equivalent-1624762) | 動いた後の位置を読み、ずれた分だけ戻します。動かない版でも同じ結果になります |
| 成功と返っても、実際には変わっていないことがある：[25.3 beta](https://forums.creativeclouddeveloper.com/t/silent-failure-executetransaction-with-createsetinpoint-outpointaction-shows-success-but-no-changes-applied-in-premiere-pro-25-3-beta/10765)、[26.3.2](https://forums.creativeclouddeveloper.com/t/uxp-premiere-a-class-of-apis-report-success-resolve-before-the-operation-is-applied-or-validated-in-out-setters-importfiles-importaecomps-create-action-repro-in-shipping-26-3-2/12358) | 素材は、まとまりの分をすべて置いてから 1 回読み戻します。その後は、まとめた操作（イン点、アウト点、位置、無効）が 1 つ終わるたびに読み戻します。1 つでも変わっていなければ止めます |
| 音声だけを前に動かすと、映像とのリンクが切れる：[報告](https://forums.creativeclouddeveloper.com/t/reatemoveaction-bugs-invisible-same-source-clip-after-move-and-av-link-breaks-on-backward-audio-move/11831) | 映像と音声を 1 回の操作でまとめて動かします。リンクは手順 7 で目視します |
| v26.2 で、通信の許可が効かないことがある：[報告](https://forums.creativeclouddeveloper.com/t/installed-uxp-plugin-only-gets-network-permission-after-udt-loads-dev-version-in-same-session-premiere-26-2/11881) | つながるまで自動で試し直し、エラーをパネルに出します |
| 小さな変更のたびに全クリップを詳しく読み戻すと、**Premiere が異常終了する**（26.5.3 の Mac）。変更だけ、読み取りだけでは起きず、変更をすべて終えて 0.5 秒待ってから 1 度だけ読むと起きなかった。ただし別の開発者は、**この方法でも改善はわずかで、防ぎきれない**と答えている（利用者全体で約 750 件）：[報告](https://forums.creativeclouddeveloper.com/t/how-to-prevent-ui-freezes-and-crashes-during-bulk-timeline-edits-via-uxp-api/11882) | Mac v26.5.4 の 100 カットの配置で、2 回起きた（0.1.1 は配置中、0.1.2 は照合が終わった約 1 秒後）。止まった場所は、どちらも報告に挙がっているもの（`ConcludeDeferred`、`napi_delete_reference`）と同じ。0.1.2 で、配置中は新しく置いたクリップだけを読み、全体の照合は 0.5 秒待ってから最後に行うようにしたが、**止まらなかった**。0.1.3 で、全カットをまとめて置き、まとめて直す方式に変えた（受け取るクリップの数は、模擬の Premiere で 100 カットのとき約 41,500 個から約 1,000 個）。0.1.3 では、実機の 100 カットを 2 回試し、異常終了しなかった。2 回だけなので、直ったとは言い切れない。0.1.4 で、受け取る数を作る前に見積もり、多すぎれば始めないようにした（下の「決めたこと」）。0.1.4 でも 100 カットを 2 回試し、異常終了しなかった |

## 決めたこと

- **通信の許可は `"domains": "all"`**：公式の[マニフェストの説明](https://developer.adobe.com/premiere-pro/uxp/plugins/concepts/manifest)にある書き方です。`ws://` とポート番号を個別に許可する書き方は公式資料に例がなく、これを使うと、つながらない原因が書き方なのか Mac の制限なのか区別できなくなります。つなぐ先は、プログラムの中で `127.0.0.1` に固定しています。
- **Mac の `ws://`**：[通信の説明](https://developer.adobe.com/premiere-pro/uxp/resources/recipes/network)には「macOS は `http://` を制限する」とあり、`ws://` については書かれていません。実機では、v26.5.4 で `ws://127.0.0.1` が通りました（2026-12-31）。v25.6.6 は未検証です。
- **音声の誤差**：映像は 1 tick のずれも許しません。音声はサンプルの境目でしか切れないため、1 サンプル（32kHz で約 0.03 ミリ秒）までの差を同じとみなします。
- **処理の順序**：Premiere から受け取るクリップの数を減らすため、カットをまとめて扱います。
  1. できあがりの位置より後ろに、カットごとの区画を取り、素材を 1 つずつ置きます。素材を丸ごと上書きしても、消えるのは前に置いた素材の余りだけです。区画の順番は、できあがりの順番と同じです。動かすときに、カット同士の前後は入れ替わりません（0.1.4 までは入れ替わることがあり、Premiere の一覧の順が乱れました）。長い素材の後に短い素材を置くときは、余りの切れ端が残らない所まで、区画を後ろにずらします。
  2. イン点、アウト点をまとめて付け、できあがりの位置へまとめて動かし、最後に無効にします。1 つ終わるたびに読み戻し、違えば止めます。
  - 1 回の操作にまとめた動作がどの順で実行されるかは、公式資料に書かれていません。そのため、どの順でもカット同士が重ならない位置に区画を取っています。
  - シーケンスの長さは 24 時間までという[報告](https://community.adobe.com/questions-729/is-there-a-maximum-length-for-a-sequence-1409015)があります（公式資料では未確認）。区画の合計が 8 時間を超えるときは、何回かに分けます。
  - 区画の広さは、実際に置かれる範囲とカットの区間から決めます。In/Out 点のない素材は、先頭からカットの終わりまでです。In/Out 点のある素材は、In 点からカットの終わりまでです。カットが In 点より前から始まるときだけ、クリップが前後に伸びる分を足します（0.1.3 までは、点のある素材に全長の 2 倍を取っていました）。
- **受け取るクリップの数の上限（仮に 1 万個）**：シーケンスを作る前に、受け取る数を見積もります。上限を超えるなら、何も作らずに `too_many_clips` を返し、カットを分けるよう案内します。
  - 1 万という数は仮のものです。実機で異常終了したのは約 41,500 個と約 61,500 個、しなかったのは約 1,000 個で、その間は試していません。
  - 配置が何回かに分かれると、1 回ごとに、終わったカットもすべて受け取り直します。そのため、長い素材のあちこちから多くのカットを取ると、カット数の割合以上に増えます。
  - 1 カットにつき映像 1 本と音声 1 本として数えます。素材の音声が何本のクリップになるかを、作る前に知る API は、公式資料に見つかりませんでした。**音声が 2 本以上入る素材では、実際の数が見積もりより多くなり、上限を超えることがあります。**操作の結果がすぐに反映されず、読み直したときも増えます。
  - 途中で止まると、どのカットまで終わったかは「まとまり」の単位でしか分かりません。カットが仮の位置に残ることもあります。
- **フレームレート**：1 つのシーケンスに使う素材は、すべて同じフレームレートに限ります。
