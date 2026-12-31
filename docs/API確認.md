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

## 分かっている不具合の報告

利用者による報告で、Adobe の公式な発表ではありません。実機で確かめる必要があります。

| 報告 | この PoC への影響と対応 |
| :--- | :--- |
| v26.2 で、映像クリップの `createSetInPointAction` の結果が、**保存して開き直すと元に戻る**（音声は戻らない）：[報告](https://community.adobe.com/bug-reports-728/trackitem-createsetinpointaction-does-not-persist-across-save-reopen-for-video-tracks-in-uxp-in-points-revert-to-the-source-clip-s-original-in-point-audio-trackitems-unaffected-regression-in-26-2-1624188) | Mac の v26.5.4 では、手動の確認で問題は見つかりませんでした（2026-12-31）。フレーム単位の照合（手順 6 の `reopen`）はしていないため、直ったとは言い切れません。別の方法へは自動で切り替えません |
| In 点を変えると、クリップの開始位置も一緒に動く版がある：[質問](https://community.adobe.com/questions-729/uxp-premiere-pro-how-to-slip-edit-a-videocliptrackitem-razor-blade-equivalent-1624762) | 動いた後の位置を読み、ずれた分だけ戻します。動かない版でも同じ結果になります |
| 成功と返っても、実際には変わっていないことがある：[25.3 beta](https://forums.creativeclouddeveloper.com/t/silent-failure-executetransaction-with-createsetinpoint-outpointaction-shows-success-but-no-changes-applied-in-premiere-pro-25-3-beta/10765)、[26.3.2](https://forums.creativeclouddeveloper.com/t/uxp-premiere-a-class-of-apis-report-success-resolve-before-the-operation-is-applied-or-validated-in-out-setters-importfiles-importaecomps-create-action-repro-in-shipping-26-3-2/12358) | 1 操作ごとに読み戻し、変わっていなければ止めます |
| 音声だけを前に動かすと、映像とのリンクが切れる：[報告](https://forums.creativeclouddeveloper.com/t/reatemoveaction-bugs-invisible-same-source-clip-after-move-and-av-link-breaks-on-backward-audio-move/11831) | 映像と音声を 1 回の操作でまとめて動かします。リンクは手順 7 で目視します |
| v26.2 で、通信の許可が効かないことがある：[報告](https://forums.creativeclouddeveloper.com/t/installed-uxp-plugin-only-gets-network-permission-after-udt-loads-dev-version-in-same-session-premiere-26-2/11881) | つながるまで自動で試し直し、エラーをパネルに出します |

## 決めたこと

- **通信の許可は `"domains": "all"`**：公式の[マニフェストの説明](https://developer.adobe.com/premiere-pro/uxp/plugins/concepts/manifest)にある書き方です。`ws://` とポート番号を個別に許可する書き方は公式資料に例がなく、これを使うと、つながらない原因が書き方なのか Mac の制限なのか区別できなくなります。つなぐ先は、プログラムの中で `127.0.0.1` に固定しています。
- **Mac の `ws://`**：[通信の説明](https://developer.adobe.com/premiere-pro/uxp/resources/recipes/network)には「macOS は `http://` を制限する」とあり、`ws://` については書かれていません。実機では、v26.5.4 で `ws://127.0.0.1` が通りました（2026-12-31）。v25.6.6 は未検証です。
- **音声の誤差**：映像は 1 tick のずれも許しません。音声はサンプルの境目でしか切れないため、1 サンプル（32kHz で約 0.03 ミリ秒）までの差を同じとみなします。
- **処理の順序**：前のカットから順に置きます。素材を丸ごと上書きしても、その時点で後ろには何もないため、配置済みのカットは壊れません。
- **フレームレート**：1 つのシーケンスに使う素材は、すべて同じフレームレートに限ります。
