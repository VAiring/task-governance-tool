# 第37〜51世代の証拠と反例

対象は旧Task `tg_task_e86cc546933f78ee` の第37〜51世代。保持されている正式形式の回答原本は **21件**（変更要求17、合格3、判定不能1）。12世代の原本に延べ **34指摘**（High 2、Medium 27、Low 5）がある。同じ事象の独立報告と、合格回答に含まれるLowを数えた。G37・G39・G40には判定原本を確認できず、総指摘数は確定できない。以下は失敗した実装での観測であり、基点 `acd2f70c` に同じ欠陥があることを意味しない。

## 世代・枠・登録の分母

世代番号はPacketの `review_target.generation`、候補は `material.json` の `target.generation` で照合した。判定欄の数字は回答原本の `findings` の件数。「—」は数えられる判定原本がない状態。G50の2経路を含め、Packetのある13組26枠のうち原本あり21枠、欠けた5枠はG38枠1、G49枠2、G50自動両枠、G50手動枠1である。これらの中断理由と、一括登録に至ったかどうかは原本の有無とは別に記録する。

| 世代 | 経路・Packet | 枠1 | 枠2 | 原本指摘 | 根拠・限界 |
|---|---|---|---|---:|---|
| G37 | 候補 | 原本なし | 原本なし | — | 116パス。資材上の対象値はG38と同じ。判定はG38に一度だけ計上。 [検証資材](../../../build/verification/e86cc546-g37/material.json) |
| G38 | [自動](../../../build/verification/e86cc546-g38/review/packet.json) | 失敗＋回収時の割当不一致 | [変更要求 2](../../../build/verification/e86cc546-g38/review/review-2.json) | 2 | 枠1はホスト上で初回ターンが失敗、原本なし。一括登録未着手。 |
| G39 | 候補 | 原本なし | 原本なし | — | [初期候補](../../../build/verification/e86cc546-g39/material.json)と[訂正候補](../../../build/verification/e86cc546-g39-terminal/material.json)は対象値の異なるG39。初期候補の標準入口で旧枠の割当照合が失敗。正式判定は確認できない。 |
| G40 | 候補の呼称 | 原本なし | 原本なし | — | 「第40世代」と報告された[後続Packet](../../../build/verification/e86cc546-g40-terminal/review/packet.json)はG41。G40として確定した審査の証跡は得られなかった。 |
| G41 | [自動](../../../build/verification/e86cc546-g40-terminal/review/packet.json) | [変更要求 3](../../../build/verification/e86cc546-g40-terminal/review/review-1.json) | [変更要求 2](../../../build/verification/e86cc546-g40-terminal/review/review-2.json) | 5 | `g40-terminal` 内の実Packet・固定資材の世代はどちらも41。 |
| G42 | [自動](../../../build/verification/e86cc546-g42/review/packet.json) | [変更要求 3](../../../build/verification/e86cc546-g42/review/review-1.json) | [変更要求 2](../../../build/verification/e86cc546-g42/review/review-2.json) | 5 | 枠1にLow 1件を含む。 |
| G43 | [自動](../../../build/verification/e86cc546-g43/review/packet.json) | [変更要求 2](../../../build/verification/e86cc546-g43/review/review-1.json) | [変更要求 2](../../../build/verification/e86cc546-g43/review/review-2.json) | 4 | 2枠が同じ誤拒否を独立に報告。延べ4件、ここでの論点は3件。 |
| G44 | [自動](../../../build/verification/e86cc546-g44/review/packet.json) | [変更要求 1](../../../build/verification/e86cc546-g44/review/review-1.json) | [合格 0](../../../build/verification/e86cc546-g44/review/review-2.json) | 1 | 枠2の合格にも原本あり。 |
| G45 | [自動](../../../build/verification/e86cc546-g45/review/packet.json) | [変更要求 2](../../../build/verification/e86cc546-g45/review/review-1.json) | [変更要求 1](../../../build/verification/e86cc546-g45/review/review-2.json) | 3 | 2枠を公開Receiptで照合。 |
| G46 | [自動](../../../build/verification/e86cc546-g46-verified/review/packet.json) | [変更要求 3](../../../build/verification/e86cc546-g46-verified/review/review-1.json) | [判定不能 0](../../../build/verification/e86cc546-g46-verified/review/review-2.json) | 3 | 固定126パスを照合したが、枠2は変更・依存の網羅に至らず。判定不能は1回答、指摘0件、合格0件。 |
| G47 | [自動](../../../build/verification/e86cc546-g47/review/packet.json) | [変更要求 2](../../../build/verification/e86cc546-g47/review/review-1.json) | [合格 1](../../../build/verification/e86cc546-g47/review/review-2.json) | 3 | 枠2のLowも1件として算入。 |
| G48 | [自動](../../../build/verification/e86cc546-g48/review/packet.json) | [合格 0](../../../build/verification/e86cc546-g48/review/review-1.json) | [変更要求 1](../../../build/verification/e86cc546-g48/review/review-2.json) | 1 | 2枠を公開Receiptで照合。 |
| G49 | [自動](../../../build/verification/e86cc546-g49/review/packet.json) | [変更要求 2](../../../build/verification/e86cc546-g49/review/review-1.json) | 初回ターン失敗 | 2 | 枠2の回答原本なし。一括登録未着手。枠1のLowは再評価で別Handoffに移管。 |
| G50 | [自動](../../../build/verification/e86cc546-g50-final/review/packet.json) | 中断・取得不能 | 中断・割当不一致 | — | 旧通知IDが指す自動試行。2枠の中断理由は不明。 |
| G50 | [手動](../../../build/verification/e86cc546-g50-final/manual-review/packet.json) | ホスト判定で停止 | [変更要求 1](../../../build/verification/e86cc546-g50-final/manual-review/review-2.json) | 1 | 同じ対象値を継承。枠1原本なし。一括登録未着手。 |
| G51 | [手動](../../../build/verification/e86cc546-g51/review/packet.json) | [変更要求 1](../../../build/verification/e86cc546-g51/review/review-1.json) | [変更要求 3](../../../build/verification/e86cc546-g51/review/review-2.json) | 4 | 2枠とも公開Receipt・4件とも公開Findingを照合。 |

元の[作業チャット](codex://threads/01a10f43-335a-7811-ae66-7359719cf1b4)では、G38はターン `01a23dd6-c2ca-7121-a703-0aede79f5e98`、G39受付拒否は `01a23e2c-3916-7922-9a08-f84d08d71d19`、G40の呼称訂正は `01a23e78-f7a1-7a92-a3d6-f3c4c36661c4`、G46の判定不能は `01a24142-6e7d-7493-a785-7b93f06e216e`、G49の欠測・再評価は `01a2429a-fa69-7e53-be24-df8d81826845`、G50の自動・手動の区別は `01a242e5-9b1d-7ce2-a714-f4a01dcdc1fc`・`01a242e9-9b25-7b61-8b2d-ca01763572b6`、G51の手動開始は `01a242f5-34a9-75a2-85fc-dd50b51eebc0` に記録されている。G38の中断回答の追補回収は別Task `tg_task_37cc8f17d9656a53`。G38の2件は元Taskの回帰として扱われた。

## 指摘ごとの引受と試験

行識別子は「世代‐枠‐原本中の指摘順（1始まり）」。G50は手動枠の原本を指す。引受欄は設計の担当単位で、A1は対象同一性・再提示、A2は検証終端・片付け、A3はレビュー起動・原本・登録・継続、N1は修正案内の根拠、N2は配信権限、S1は移行互換、S2は読取・検索量、H1は別件である。「両入口」は訂正対象の予約とRunner受付であり、予約後に状態が変わるケースではintentの書込時点までを調べる。引受ごとに右欄の反例を一つの契約に収め、原本の行数を実装ガードの本数には使わない。

| 原本・指摘番号 | 重大度 | どの操作で何を誤ったか | 引受 | 試験入力と期待結果 |
|---|---|---|---|---|
| [G38-2-1](../../../build/verification/e86cc546-g38/review/review-2.json) | Medium | 準備が古く、起動前に拒否された場合にも、作られない起動記録を要求した。 | A3 | 起動に入っていないことと旧通知の受領が確定すれば訂正差分を両入口で受理。起動開始後も記録だけ失われた場合は保留する。 |
| [G38-2-2](../../../build/verification/e86cc546-g38/review/review-2.json) | Medium | 観測のない通常Runner試行にも、委譲専用のofferを要求した。 | A2 | 通常試行の出所と再起動後の片付けが元のRunner記録で確定すれば両入口を通す。出所不明なら新規実行を始めない。 |
| [G41-1-1](../../../build/verification/e86cc546-g40-terminal/review/review-1.json) | High | 検証失敗通知があるだけで、元のRunner試行・終端観測が欠落しても通った。 | A2 | 失敗通知と受付記録だけでは両入口を止める。試行・観測が一致する完了、立証された未起動、片付けだけの終了を、それぞれの証拠で区別する。 |
| [G41-1-2](../../../build/verification/e86cc546-g40-terminal/review/review-1.json) | Medium | 枠の未使用を記録だけで決め、発行済みパスの原本・セッション付帯ファイルを読まなかった。 | A3 | 未使用とされた枠に付帯ファイルだけを復元すれば両入口を止める。原本と付帯ファイルがなく未起動が確定する枠を通す。 |
| [G41-1-3](../../../build/verification/e86cc546-g40-terminal/review/review-1.json) | Medium | 履歴照会タイムアウトの結果でもある `collection_pending` を一律に拒否し、元の初回ターンを確かめなかった。 | A3 | 受領済み通知だけでは未確定。正しい担当・初回ターンの終了と下流の確定を確認できれば訂正差分を通し、稼働中・所在不明なら両入口を止める。 |
| [G41-2-1](../../../build/verification/e86cc546-g40-terminal/review/review-2.json) | High | 既にターン終了を記録した分岐で訂正差分かを確かめなかった。 | A1 | 旧回答欠落後、旧ターン終了済みでも同じ内容は新規予約・実行受付とも拒否する。確定済みの旧offer再提示と区別する。 |
| [G41-2-2](../../../build/verification/e86cc546-g40-terminal/review/review-2.json) | Medium | 既知のターン終了を使う分岐で、未公開とされた枠の原本と付帯ファイルを照合しなかった。 | A3 | 保存済み終端の場合も、旧原本・付帯ファイルに矛盾があれば訂正差分でも両入口を止める。 |
| [G42-1-1](../../../build/verification/e86cc546-g42/review/review-1.json) | Medium | 元の試行・Plan・対象が合えば、Manifestの予約済みコミット件名が別のofferを示しても受理した。 | A2 | 件名を持つ旧offerのManifestだけを差し替えると両入口を止める。完全一致時と件名を持たない旧形式を区別する。 |
| [G42-1-2](../../../build/verification/e86cc546-g42/review/review-1.json) | Medium | 収集中の対象変更を記録する書き手が、Taskの受付排他を取らずに旧枠を無効化できた。 | A3 | Taskの受付中に元資料の選択が変わっても無効化は割り込まない。Task→資料の順序を共有し、両方が取れた時点の対象で判断する。 |
| [G42-1-3](../../../build/verification/e86cc546-g42/review/review-1.json) | Low | 委譲試行と通常の片付けが混在すると、同じ受付でTaskと契約を二度検証した。 | S2 | 両種を含む1回の受付でも同じTask・契約版の検証は1回。各試行それぞれの片付けと証跡は確認する。 |
| [G42-2-1](../../../build/verification/e86cc546-g42/review/review-2.json) | Medium | 一方の回答が欠けると、もう一方の有効な修正要求がある場合も、元の枠に必要な操作しか通知しなかった。 | N1 | 未登録でも有効な当該世代の原本が修正要求なら、部分通知に修正案内を1回だけ含める。根拠がなければ枠の案内のみを1回送る。 |
| [G42-2-2](../../../build/verification/e86cc546-g42/review/review-2.json) | Medium | 一部未取得の回答で、別枠が「保存済み」の場合にはその原本を検証しなかった。 | A3 | 欠落枠が終端でも、保存済み兄弟枠の原本が発行先にない・ダイジェストが違う場合は両入口を止める。 |
| [G43-1-1](../../../build/verification/e86cc546-g43/review/review-1.json) | Medium | 訂正のステージに伴う正当な旧回収の無効化まで、終端照会前に拒否した。 | A3 | 旧枠が `binding_mismatch` でも正当な無効化で、元担当の初回ターン終了・未公開・未登録・Git未操作が確定すれば訂正対象を通す。 |
| [G43-1-2](../../../build/verification/e86cc546-g43/review/review-1.json) | Medium | 差分の内容比較に基点コミットIDを含めたため、空コミットだけで訂正と認定した。 | A1 | 基点コミットだけが違い、基点tree、stage-zero、ステージ差分が同一なら両入口で新規受付を拒否する。差分内容の変更を対照にする。 |
| [G43-2-1](../../../build/verification/e86cc546-g43/review/review-2.json) | Medium | 訂正ステージが先に入り回収が無効化されると、起動の割当と終了が正しくても新規委譲を拒否した。枠1 #1と同じ事象を独立に報告。 | A3 | 訂正済み・元ターン終了・公開登録未着手を両入口で受理。稼働中または公開結果不明を拒否。枠1の反例を共有する。 |
| [G43-2-2](../../../build/verification/e86cc546-g43/review/review-2.json) | Medium | 片付けだけの旧試行を常に件名NULLと比較し、移行38の印が付いた旧形式を除外した。 | S1 | 件名のない元offerと正規移行印の組を両入口で受理。件名付きofferでは件名不一致、出所不明の印を拒否する。 |
| [G44-1-1](../../../build/verification/e86cc546-g44/review/review-1.json) | Medium | ローカル `offered` を未受付と見なし、同じIDの終端・片付け済みnative試行を候補から除外した。 | A2 | 同一試行IDのnative実行記録を復元すれば両入口を止める。別IDの通常試行が世代を使っただけで元offerの未使用が確認できれば訂正を通す。 |
| [G45-1-1](../../../build/verification/e86cc546-g45/review/review-1.json) | Medium | 確認済みプロジェクト移動後、旧レビュワー初回ターンを新しい作業ディレクトリで照合した。 | A3 | 移動の系譜が確認済みなら旧起動時のbindingで終了を照合し、新規受付の両入口に同じ結論を返す。無関係な場所の履歴は使わない。 |
| [G45-1-2](../../../build/verification/e86cc546-g45/review/review-1.json) | Medium | 片付けだけの旧offerが確認済み移動前のbindingを指すと、元の片付けを調べる前に拒否した。 | A2 | 正当な移動前のbinding、正しい片付け、受領、下流未着手が揃えば両入口を通す。そのいずれかが矛盾すれば止める。 |
| [G45-2-1](../../../build/verification/e86cc546-g45/review/review-2.json) | Medium | offerとその一覧が消え、正式な終端観測と件名付きcaptureだけが残ると、旧試行を発見できなかった。 | A2 | この組を部分復元した場合、元の起動・登録・Git状態を確定できるまで両入口で新規試行を作らない。 |
| [G46-1-1](../../../build/verification/e86cc546-g46-verified/review/review-1.json) | Medium | 同じ契約版を参照する旧世代ごとに再検証し、受付排他中の処理を重複させた。 | S2 | 同一契約版の世代を増やしても、1受付トランザクション中の当該版の検証は1回。個々の世代の証跡を壊した場合はなお拒否する。 |
| [G46-1-2](../../../build/verification/e86cc546-g46-verified/review/review-1.json) | Low | 旧bindingの系譜だけを別の読取接続で照合し、同じ受付が二つの時点を混在させた。 | S2 | 移動ありでもnative証跡と系譜を同じ読取スナップショットで照合する。移動なしも同じ共有経路を通す。 |
| [G46-1-3](../../../build/verification/e86cc546-g46-verified/review/review-1.json) | Low | 仕様の保存範囲がsource 37までで、既存のsealed Evidence 38・39の扱いが欠けた。 | S1 | 38・39由来のsealed Evidenceを移行前後で比較し内容・意味を保存する。新規証拠の版とは区別し、仕様と移行試験を揃える。 |
| [G47-1-1](../../../build/verification/e86cc546-g47/review/review-1.json) | Medium | ローカル記録がない場合、nativeな継続検索は提案中の世代自体を範囲から外した。 | A3 | 同じ世代に開始済みの継続が1件だけ残れば両入口を止め、二重起動しない。古い世代の未確定継続も同様に扱う。 |
| [G47-1-2](../../../build/verification/e86cc546-g47/review/review-1.json) | Medium | 予約時に得た片付け証明を使い続け、intentの書込時に元の片付けイベントが消えても通った。 | A2 | 予約後に片付けイベントを除くと書込トランザクションで新しいintentは0件。元の組が保たれる対照では1件だけ記録する。 |
| [G47-2-1](../../../build/verification/e86cc546-g47/review/review-2.json) | Low | 履歴captureごとにowner遷移とbindingの組合せを試し、5 bindingで20→80 captureとした際にdigest計算が1,069→16,279回になった。 | S2 | 保持済みのTask・captureの証拠で候補を先に絞る。対象のない履歴・bindingの組合せでdigest計算が膨らまず、該当する旧試行は照合される。 |
| [G48-2-1](../../../build/verification/e86cc546-g48/review/review-2.json) | Medium | 登録ヘッダーの重複枠とnative明細の対応を一対一で照合せず、部分一致で予約し得た。 | A3 | ヘッダー `[1,1]`・明細 `[1,2]` は公開前に拒否し、受付でも新規intentを作らない。正しい `[1,2]` で各明細を1度ずつ使う。 |
| [G49-1-1](../../../build/verification/e86cc546-g49/review/review-1.json) | Medium | 本文選択後の親ターン末尾読取中に、世代・有効判定が変わっても古い修正案内を送った。 | N1 | 送信予約時に世代か有効判定が変われば旧修正案内を省く。枠通知に配信権限がある場合は必要な枠操作だけを1回送る。 |
| [G49-1-2](../../../build/verification/e86cc546-g49/review/review-1.json) | Low | 世代上限で後続番号を先に計算して同じofferの回復を阻むとの低指摘。真正な保存経路での再評価は現タスクの回帰を再現しなかった。 | H1 | 保存できる上限 2^53−1 は旧版・候補とも同じ試行へ復帰。2^53 と 2^63−1 は両版とも件名予約で保存不可。上限拡張を別Handoffで扱う。 |
| [G50-2-1](../../../build/verification/e86cc546-g50-final/manual-review/review-2.json) | Medium | 部分通知で親の末尾読取後に登録段階と判定だけを見直し、未登録原本が消えても修正案内を送った。 | N1 | 世代と登録段階を固定し、末尾読取中に修正要求の原本だけを除く。予約時に修正案内を外し、配信可能なら不足枠の案内だけ1回送る。 |
| [G51-1-1](../../../build/verification/e86cc546-g51/review/review-1.json) | Medium | 全枠に公開記録があると、最終読戻しが失敗した未完バッチでも、取得成功とされた兄弟枠の原本を確認しなかった。 | A3 | 公開記録2件・未登録・要注意通知受領で、成功枠の原本を削除／別内容に置換する二例とも予約・intentを止める。正しい原本と確定した各枠を対照にする。 |
| [G51-2-1](../../../build/verification/e86cc546-g51/review/review-2.json) | Medium | 部分復元で真正な件名付きManifestとArtifact Referenceだけが残った。旧offer・一覧・Runner graphがないと候補に上がらなかった。 | A2 | 参照整合のあるこの部分復元で新規予約は成立せず、新規intentは0件。元の証拠一式がある対照では元の試行へ結び付く。 |
| [G51-2-2](../../../build/verification/e86cc546-g51/review/review-2.json) | Medium | 親末尾読取中にGit ignoreが外れたとき、配信拒否を『修正案内を省く』と取り違え、枠通知を予約・送信した。 | N2 | 親末尾読取中に対象レポートの有効なignoreを外す。本文形式にかかわらず送信0回、予約未使用。権限があり根拠だけ消えた場合と分ける。 |
| [G51-2-3](../../../build/verification/e86cc546-g51/review/review-2.json) | Medium | 完全形式の要注意通知では、回収権限撤回後の未登録原本を親末尾読取後に確かめず、古い修正案内を送った。 | N1 | 完全形式でも、登録前に根拠原本が消えれば修正案内を省く。配信権限があれば元通知のみ1回、配信権限まで失われれば0回。原本が有効なら案内を1回含める。 |

## 正式登録と再評価で照合できる範囲

公開CLIの `task show --repo . tg_task_e86cc546933f78ee --audit --json` は、取得時点で直近のReceipt 10件を返した。次のIDは `tg_review_receipt_` に続く部分である。すべての世代で原本が正式に登録されたと推定することはできない。[公開監査の件数境界](../../../task-governance-tool/references/cli_contracts.md#task-audit-detail)

| 世代 | 枠1 Receipt | 枠2 Receipt |
|---|---|---|
| G45 | `989c931e1cc0f3e1` | `37a3912482846fff` |
| G46 | `93874f577288df1e` | `b53cb7b53d5c2e8e` |
| G47 | `54d0854ab4f0ca36` | `9ecc539f83d54342` |
| G48 | `2ae9543040de5fb9` | `37e8eecd3f1b9773` |
| G51 | `f7be1624e4320040` | `917b6ab82ede622c` |

公開監査に出た10件のFindingは次の対応である。IDは `tg_review_finding_` に続く部分。G46-1-2 `32b68e451f8b3891`、G46-1-3 `cbf6a431cf9dceaa`、G47-1-1 `5e2cd410963c9bfc`、G47-1-2 `c0ac197b7f1528cd`、G47-2-1 `1a1a324dfb358e28`、G48-2-1 `95580a0bca05fad4`、G51-1-1 `aece0abf300fc7c0`、G51-2-1 `753fa4d4dd24b890`、G51-2-2 `c092e9d445b749b7`、G51-2-3 `91d727cc9037df34`。G51の4件はロールバック後も当該旧Taskで未解消として取得できた。

G41〜44は、当時の作業チャットで各世代の指摘5・5・4・1件の解消登録の報告を確認した。該当ターンは順に `01a23ec1-8cc8-79c1-990e-9f6aff330dca`、`01a23fb1-2eb6-7bf2-afd7-f8439573b99c`、`01a24032-603c-7451-b668-2b68e552527f`、`01a24090-c284-71d0-9304-8413540c151d`。この報告と、上表の現用公開監査で取得したReceiptを区別する。G38・G49・G50は当時の調査報告で一括登録未着手を確認した。G37〜51の固定原本では、同じ枠の正式再評価の追加回答は確認できなかった。G49-1-2の旧版比較は担当者による切り分けで、独立レビュワーによる正式な再評価Receiptではない。

G49-1-2の振り分けは公開CLIの `handoff show --repo . tg_handoff_98a86bcaa33e754a --json` でも確認できる。真正な予約・保存経路で差が出ないため、将来保存可能な世代上限を拡張する場合の論点として `pending_handoff` に残っている。[元回答](../../../build/verification/e86cc546-g49/review/review-1.json)

G46枠2の判定不能は、実装の欠陥数を増やす材料ではなく、I1が引き受けるレビュー可能性の反例である。126パスの固定対象を同定できても、主要経路の確認と32試験の合格だけでは依存先を含む全変更を判定できなかった。適用対象外の試験資料5件や書込を伴う試験の制約を特定している。再設計の統合レビューでは、各単位が担う判断・試験・許可された固定資料と、その単位で未確認の部分を読み分けられる状態を確認する。[判定不能の原本](../../../build/verification/e86cc546-g46-verified/review/review-2.json)
