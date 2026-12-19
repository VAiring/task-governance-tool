# Windows Desktopでの検証開始と受付の実証

`tg_task_eff10478d33da66d` の隔離実測。試験先は
`C:/WorkSpace/tg-auto-entry-proof-20261125`、Taskgovの基準は
`8c307a8d751c3d807b4ed6567c4e83fe0e72de09`。Windows Desktopの同梱CLIは
`0.171.0-alpha.13.2`、シェル実行のPrimary Runtimeは
`26.1119.907.0`。試験用Gitの基準コミットは
`82b942b749289027c86e3c527ca4901e5adb2d42`。

## 実測

予約が一度も作られていない合成Taskで、親が通常の
`prepare-finalization … target … --kind git_snapshot` を最初に1回実行し、
同じツール応答で `worker_accepted` と
`parent_may_end=true` を受け取った。受付された開始ターンにはシェル1件、
親による経路選択、専用MCP呼び出し、ID転記、追加の受付確認、途中照会、
レビュー起動が各0件だった。親ターンは受付後に終了した。

開始前に合成Task `tg_task_b759bec953aef5bf` の公開対象世代0、ネイティブ
予約ジャーナルの不在、シェル受付候補0件を親とは別に確認した。始動後は
元親 `01a21033-8b52-74a3-b150-6822113f52fd` のターン
`01a21034-ff95-7772-ac3d-c5984639c705` にただ1件の候補とRunner試行
`tg_verification_runner_attempt_03777c3bce2c3a6e` が結び付き、対象世代は1。
対象は `sha256:2feebcd8e3c89b94558646fca73ac192821519dacf3344432b583dc345060502`、
シェル項目は `exec-275c9503-371a-473e-af9f-0e25004b1daf`。シェルの実行時間は
12.448秒、開始ターン全体は45.286秒だった。`verification_failed` の通知は
`01a21035-eecd-72a0-bb85-6b2ad82e8913` で1件受領し、そのターンのシェルと
専用MCPは各0件。所有権を設定した準備ターンを測定から除いている。

Taskgovが実行した内部Hookとホスト照合はこの親の操作数と区別する。
Taskgovは元のTurnと固定対象に実Runner試行を1件保存した。
故意に非ゼロで終了する試験なので、Runnerは `step_nonzero`、
親通知は `verification_failed` が1件、レビュー起動と統合完了は各0件だった。
受付は `auto_finalize=true` の既存ワーカーに結び付いていた。

| 観測 | 元親 | 公開ターンまたは固定結果 |
| --- | --- | --- |
| 未予約からの最初の1回 | `01a21033-8b52-74a3-b150-6822113f52fd` | `01a21034-ff95-7772-ac3d-c5984639c705`。30秒待機、受付1件、実Runner試行1件 |
| 既定のシェル待機上限 | `01a21022-059a-78d2-a9ad-4fde38f61cd1` | `01a21022-a1fe-7540-ab14-f46aa016afee`。予約は保存、対象世代0 |
| 同じ予約を1回受理 | 同じ親 | `01a21023-adff-7830-87a4-d94d9fe2e324`。シェル1件、親の受付確認0件 |
| 実Runner試行 | 同じ親・同じ受付ターン | `tg_verification_runner_attempt_4a8365be4bfa37d3`、対象世代1、`sha256:2feebcd8e3c89b94558646fca73ac192821519dacf3344432b583dc345060502` |
| 失敗通知の受領 | 同じ親 | `01a21024-936e-7c30-830f-5ea3a73b6cae`。受信後のシェルとMCPは0件 |
| 受領後の再提示 | 同じ親 | `01a21025-d59f-71f0-b330-395fcc4ba935`。予約・対象・通知は同じ、増分0件 |
| 別親 | `01a2101c-4ceb-7470-bcd2-d70d00b6cd8b` | `01a21025-285d-79b0-a7ee-c6d01a6f97c4`。`task_not_owned`、予約作成0件 |
| ステージ対象の変更 | 元の親 | `01a21027-4ac0-7960-b120-1d0618df7e23`。`review_target_mismatch` |
| 古いターン | `01a21028-c820-78b1-8eb2-8ec6aecc00df` | `01a21029-73ed-7723-bb72-f4519cf0d1b7`。`public_parent_or_turn_mismatch`、対象世代0 |
| 受付応答の消失 | 同じ対照用の親 | `01a2102a-aa93-7b33-85cc-b5c368b98c0d`。受付を保存した後にプローブが応答だけを抑止。親は判定不能を報告 |
| 応答消失後の失敗通知 | 同じ対照用の親 | `01a2102b-b762-7723-98c7-cee935e15036`。失敗通知1件を受領 |
| 応答消失後の再提示 | 同じ対照用の親 | `01a2102d-7a66-76c2-a964-0eb82a6091e7`。元の実Runner試行 `tg_verification_runner_attempt_e6f36f1cec5cadae`、対象世代1、通知1件のまま |

## 再現条件

1. 基準コミットのコピーで [試験パッケージ差分](isolated-package.patch) を適用し、
   適用済みの `task-governance-tool` を試験先の
   `.agents/skills/task-governance-tool` に物理配置する。差分は配布マニフェストと
   その中でハッシュを持つ5ファイルを揃える。
2. 試験先に [MCPプローブ](probe.py) を置き、`.proof-observations` を作成して
   Gitで無視する。`/.taskgov/` と `/reviews/` も実効Git ignoreに含める。
   `git check-ignore -- .proof-observations/probe .taskgov/probe reviews/failure/packet.json`
   で3箇所を確認する。[接続例](mcp-config.example.toml) は試験先の
   `.codex/config.toml`、[Hook定義](hooks.json) は `.codex/hooks.json` に対応する。
   接続例のPythonは実機で認識された物理実行ファイルを指定する。
   Codex側で試験フォルダと1件のPostToolUseを信頼する。
3. 試験プロジェクトでローカルRunner、レビュー待機、回答収集をSetupで選択する。
   通常の公開Taskコマンドで合成Taskを登録し、Runner Planの試験スクリプトを
   `fixture.py` に指定する。初期コミットの内容を `raise SystemExit(0)` とし、
   `raise SystemExit(5)` に変更したものだけをステージする。
   試験チャットで合成Taskを正規に所有してから、次のターンで開始操作を行う。
4. 同じ試験先をシェルの作業フォルダとし、シェルツールの待機を30000msにして
   次の操作を1回実行する。親から追加の専用ツール操作を行わない。

```powershell
python -I -S -B .agents/skills/task-governance-tool/scripts/review_handoff.py prepare-finalization --repo . --directory reviews/failure --commit-message "Verify the isolated failing fixture" target <synthetic-task-id> --kind git_snapshot
```

プローブはシェルの識別子と保存済みの受付候補を同じ呼び出しに紐付ける。
Hookはイベント名・親・ターン・呼び出しIDを渡す。対象のDesktopでは
MCP実行元メタデータの親とHookの親が一致し、メタデータのターン欄は欠けていた。
同じ親の公開 `read_thread` で実行中のターンと完了したシェル項目を照合する。
Workerは実行元メタデータをそのまま保持し、別の観測構造として照合済みターンを扱う。
受付・実行・結果配送には既存のRunnerと委譲ジャーナルを使う。
合成Taskの受付がある場合、MCPプローブは実Runnerを起動し、Taskgov状態を保存し、
元の試験親へ結果を送る。試験用の信頼設定とRunner権限を使う。
Hook応答の `continue: false` と `stopReason` により、確定した受付をその操作で
親に返した。[CodexのPostToolUse仕様](https://learn.chatgpt.com/docs/hooks#posttooluse)

古いターンと応答消失の対照では、別の合成Taskを使う。
`.proof-observations/control.json` に合成Task IDの `task_id` と
`mode: "stale_turn"`、直前の実ターンの `turn_id` を指定して開始操作を行う。
拒否と対象世代0を確認してから同ファイルを `mode: "drop_ack"` に切り替え、
`turn_id` を外し、全く同じ開始を再提示する。受付保存直後の応答だけが抑止される。
失敗通知を受領したら `mode: "none"` にして同じ操作を再提示し、元の試行と
通知受領の記録を照合する。後から試行や通知を追加で発行しない。

## 限界と後続へ渡す条件

- 既定待機の対照では応答が先に返り、予約だけが残った。再提示の開始ターンは
  41.541秒だった。初回1回の正対照は30000msで観測した。CLIへの追加入力は
  コミット件名で、待機時間はシェル
  ツールの設定。後続では既定の待機・タイムアウトから安全に復旧できる経路も検証する。
- 再提示後、試験プローブは親に `worker_acceptance_unconfirmed` を返すことがあった。
  同じ予約・対象世代・終端結果・受領が保存されていることは別途照合した。
  後続では保存済み終端を再提示応答に明示する。
- Windows Desktopの検証成功からレビュー・コミット・Task完了までの一巡は
  後続Taskの検証範囲。試験の `SubagentStop` は信頼未実施で、故意の検証失敗後に
  レビューは0件。PowerShellはFileSystemドライブ初期化警告を表示し、
  所有権設定時にバックアップ延期が報告された。シェルの成功終了を確認した。
- [公開親・シェル項目照合の対照](test_probe_read.py) は、適用済みパッケージの
  `scripts` ディレクトリを引数として実行できる。照合6件と委譲・ホスト回帰83件が
  合格した。試験用パッケージの配布マニフェスト320件と差分の適用可能性を照合した。
  リポジトリの文書契約チェックは39件を測定して合格した。
