# 自動検証の再委任・親通知・復旧の設計案

対象は設計タスク `tg_task_6fc7495c10a21202`。開発者とレビュワーが、旧試行のどの操作が決着していれば修正済みの差分を次の試行に渡せるかを、同じ証拠から判定するための設計である。基準コミットは `acd2f70c8c7bc4f76b3d8cbbd421c8f787da9419`、要求の基準は `tg_task_e86cc546933f78ee` の契約第11版。適用には後続実装の別の判断が要る。現行の公開入口と権限は既存の正式仕様に従う。[標準の検証入口](../../runner-execution-specification.md#delegated-integrated-verification)・[レビューと完了](../../review-completion-design.md#integrated-review-finalization)

親の操作は標準の検証開始1回である。受付を確定したworkerが検証し、その対象の検証に合格すれば発行済み枠からレビューを始める。修正や手動判断を要する結果は元の親に戻す。経過照会、受領ACK、別のMCP呼び出しを親に課さない。新しい差分の開始は新しい業務操作であり、失敗した操作の自動再実行ではない。手動であれば従来の明示的な検証、登録、完了をそれぞれの既存ゲートで行える。

## 実コードで照合した入口と書き手

| 基準版の入口 | 読み手、書き手、最後の確認点 | この設計で共有する判断 |
|---|---|---|
| 標準開始 `verification_entry.reserve → prepare_offer` | Runnerの現Task・実行・次世代とGit差分を読み、offerを排他的に保存する。予約に成功してもプロセスはまだ0件 | A1–A4を予約公開直前まで有効にする |
| project MCP `verification_entry.intake → _admit → DelegatedVerification.handle → _work_owned` | 呼出元の実チャット・ターンと権限を確認。Runnerサービスの `run_delegated_verification` がT1で起動意図を記録し、実行とT2を所有する | 同じA1–A4をT1のトランザクション内の最終照合に接続。予約時の判定を転用しない |
| 同一offerの再提示・再起動、`_reconcile / inspect_delegated_verification`、`verification_entry._resume` | 固定の試行、準備、発行済み枠と継続ラウンドを復元。受付済み意図を所有する実行のみが未開始の段階を進める | 同じ対象の新規割当を作らず、古い不明結果は不明のまま観測 |
| worker発行・回答回収、手動の収集済み回答登録、同一対象の継続 | launch journalが枠ごとに発行を所有。`Finalizer._originals / _continuation_submission`、`review_collected_results.add_collected_review_results`、continuation登録repoの `begin_collected_locked` が別々に同じ登録へ到達し得る | 最終化journalだけを読むと外部の正規登録を見落とす。発行、物理原本、全ラウンドのnative登録をA3で突合 |
| `Finalizer.execute`、手動完了、Git公開後の復旧 | 既存の `review_finalization_git.publish_candidate / published` とTaskの完了writerが各自の結果を確定。手動での完了後もその結果は有効 | A4で実際のrefと完了証拠を照合。通知から業務結果を推定しない |
| Runner失敗通知 `_notify`、最終化結果 `_notify_finalization`、収集途中の枠への対処通知 | いずれも既存の親dispatch lease、`_dispatch_notice` の親最終読取りと一度の送信意図、`_deliver_notice` の受領照合を経る | N1–N3を共通の送信予約位置に置く。本文が全体・部分・省略形式のいずれかで判定を分岐しない |
| 既存のmanaged waitによる統合結果 | `managed_direct`のfinalizerから `ManagedHost.set_finalization_result` に届き、委任workerと同じ `_finalization_notice` が本文を作る。managed waitは自身の要求・probe・対象・必要なcontinuationとタイマー削除の確定を使う | 共通の表示・受領照合は維持。送信権は各元操作のwriterに属する |

実装箇所は基準版の [標準入口](../../../task-governance-tool/scripts/task_governance_tool/verification_entry.py)、[委任worker](../../../task-governance-tool/scripts/task_governance_tool/delegated_verification.py)、[Runner](../../../task-governance-tool/scripts/task_governance_tool/verification_runner_service.py)、[最終化](../../../task-governance-tool/scripts/task_governance_tool/review_finalization.py)、[手動を含む収集結果writer](../../../task-governance-tool/scripts/task_governance_tool/review_collected_results.py)、[継続登録](../../../task-governance-tool/scripts/task_governance_tool/review_continuation_registration_repository.py)を参照。

公開CLIの `review receipt add`（単独）と `review result add`（従来形式）も旧対象に登録できる。いずれも収集バッチのdispatchを経由しない。CLIの `add_review_receipt` と `add_review_results` が確定したnative Receiptは、それだけで「旧対象への登録は未開始」という主張を覆す。一方、発行済み枠の回答登録完了を示すには、その枠・ラウンドに対応する登録証拠が要る。正規の単独Receiptに収集用sourceを要求しないし、そのReceiptを発行済み枠の代理にも使わない。[公開CLIの登録経路](../../../task-governance-tool/scripts/task_governance_tool/cli.py)

## 次の差分を受け付ける判断

判定の対象は、そのprojectの実体と認証済みbindingの履歴、元の親、Task・実行、対象世代と契約版、元offerの試行・準備・発行先で識別する。Gitは保存されたbranch・baseと固定時の変更内容を区別する。変更内容を比較する際はpath、mode、Git objectを使う。baseの移動、indexファイルの更新時刻、別ディレクトリーの選択だけでは修正を証明できない。権限を認めた時点の版・所在を、現在の別の所有者または別projectの許可で代用しない。移転済みなら元の起動時のcwdは元の認証済みbindingと照合する。

<a id="a1"></a>
### A1　対象の識別、二つの受付、旧通知の証拠

両入口は、同じ旧効果の読取りと副作用のない判定を用いる。返せる結果は「新しい予約または新規T1を許す」「既存offerを提示する」「未決の元操作を照合する」「確認済みの不整合・不許可で拒否」の四つ。既存の状態機械がそれぞれの書込みを所有する。DB記録と運用ディレクトリーは片方を起点にもう片方を捨てず、旧世代・空白の世代・提案世代に残る当該Task/親の根拠を突き合わせる。候補世代の既存痕跡に重ねて新しい意図を作らない。同じimmutable offerの厳密な再提示は元の試行に戻す。間に別の世代を挟んで古い修正対象や発行先を使い回しても新規修正として通さない。

元の親で送信受付済み・受領未確認の修正通知を根拠にする場合に限り、その元の初回登録とReceipt IDs、変更要求またはFinding、未着手のGit・完了が一致することを求める。送信意図が実際に伝えた修正根拠を証明する現形式、明示的に証明しなかった現形式、証明欄を持たない旧形式を区別する。現形式の明示的非証明または送信結果不明は一致する受領が必要。旧形式の受付済み送信は保存済みの初回修正結果と正確な登録を使えるが、旧本文を推定しない。受領または拒絶で決着した旧通知や、後のofferが有効な通知判断を供給した場合、以前の判定名を新しい差分の拒否理由にしない。初回通知を使いながら同じ差分で再評価済みなら、初回の修正根拠と、その後のラウンドを含む**現在の操作の決着**を別々に確認する。合格枠不足だけでは修正要求の証拠にならない。

予約は、関連する操作を変えられる既存の排他と一貫した読取りの下で判断し、競合したら未公開のまま再観測する。T1でも、現Git・Task・Plan・元効果を確認してから意図を確定する。同じDBの否定事実はT1と同じ取引内で確認する。運用journal側は既存の局所排他を公開またはT1まで保持し、先行offerごとの読取りハンドルは次のofferへ移る前に閉じる。ロック順序は既存writerと照合し、非待機取得失敗時は保持分を解放して取り直す。外部のhost照会は書込み取引外で行い、戻ったら対象・発行先・状態が照会時と同じか再確認する。別プロセスによる操作をobserverのメモリ上のキャッシュでは排除できない。

**排他の所有者。** 運用記録をまたぐ保護は、正規projectとTaskで識別する1個のプロセス間の受付ロックに集約する。元の親・世代は照合キーに使う。同じTaskに作用する手動writerが呼出元の違いで別のロックを取ることはない。基準版にはこの横断保証がなく、後続の「元効果の照合」単位で、コレクションの `_invalidate_basis`（呼出側が既にsource leaseを持つ経路を含む）、発行・準備・継続・元最終化・再開journalの各writerを同じ境界に接続する。読取りだけの報告でファイルやロックを新設しない。取得順は既存のproject transition排他が必要な操作ではそれを先に、次にTask受付ロック、その後に対象source・世代の短いleaseとcore DBの取引。下位leaseを持ってから上位のTaskロックへ入らず、最外の更新入口が取得して既存leaseとともに渡す。予約の最後は当該core DBの短い非待機の書込み予約（BEGIN IMMEDIATE）の中で登録の不存在を再確認し、offer公開まで他の直接登録のcommitを割り込ませず、T1では同一core書込み取引を用いる。SQLiteの待機・公開Git操作・host呼出しを挟む長時間のTask排他を作らない。外部副作用は既存のwriterが意図を確定してから排他外で行い、戻り値の記録で再取得する。間に別の受付が来れば未決意図がそれを止める。別世代の短いleaseを閉じた後も同じTask受付ロックは最後の予約公開またはT1確定まで保持される。全旧世代分のleaseを同時保持しない。[基準版の回収側writer](../../../task-governance-tool/scripts/task_governance_tool/review_answer_collection.py)・[基準版の最終化writer](../../../task-governance-tool/scripts/task_governance_tool/review_finalization.py)

<a id="a2"></a>
### A2　Runnerの終了と元試行の発見

Runnerは検証合否・実行意図・片付けを所有する。合否不明でも元の試行と正規の片付けが一致し、レビュー発行、登録、Git、完了の未開始が確認できれば、異なる対象に進める。以前の合否は補記しない。通常の検証失敗は既存経路。受付済みのT1、実行中、片付け不明、別の試行の証拠で代用した組合せでは新しいT1を作らない。判明している起動前拒否、PASS後のPacket失効、Git照会不能、実際の差分変更も各々の元の扱いを保つ。

元試行を探す起点には、Taskに属するnative target capture・Artifact ManifestとArtifact Reference、Runner attempt/observation/cleanup、元offer/索引、最終化・準備を含める。参照からManifestの主体・種類・元の契約/世代・digestと予約したcommit件名のbindingを検査する。Runner graphへの内部結合を探索条件にしない。主体が一致する正規のcaptureだけ残れば「旧効果を要照合」となり、削除された表の行数0から「旧試行なし」と判定しない。手動の元最終化に属するcaptureはその実記録と照合し、他Task・他親・古い件名未束縛の正規データを一律拒否しない。元offerが見つからない場合でも、native evidenceと元のbindingから決着できた場合に限り許す。

<a id="a3"></a>
### A3　発行済みの枠、原本、登録ラウンド

枠の発行意図、割当済みchat・初回turn、terminal観測、原本保存の記録、物理原本、native登録は別の証拠である。保存行が全枠分あることからバッチ完了を推定しない。未回答の担当・初回turn・その終了が発行journalと信頼できる観測で一致し、他の後続操作が決着していれば、新しい差分に進める。保存済みterminalと照会で得た同じterminalは等価。割当先が不明、起動結果が不明、異なるturn、残存sidecarだけ、または進行中の場合は未決。元の世代の未回答を登録したり、新しい世代の一票として移したりしない。

不完全なバッチは枠ごとの結果から判別する。保存された兄弟枠の原本は発行済み物理パス、byte上限、長さ、digest、payload、割当と照合する。未公開の枠は発行先の原本・session sidecarの双方が不存在であること、公開後の最終読戻しに失敗した枠はその実際の失敗相と残存物を区別する。参照先外、置換、不正な残存物、矛盾では次の受付を止める。物理的に確定した不存在と読取権限喪失・一時的な照会不能を区別する。現対象の修正でtrackingが失効しただけなら、それだけで元の確定済み割当・終了を否定しない。

初回、継続、手動の公開writerによる登録について、round/preparation、前ラウンドと選択、dispatchと全entry、source、Receipt、対象のManifest/Referenceおよび原本digestが往復して一致することを調べる。outer intentの「未開始」だけでは未登録を証明できない。置換済みdispatchは直後の拒否済み回答のfenceと置換先の正確なnative記録が一致して初めて決着する。失われた準備は元IDを用い、自動復旧の進捗と手動復旧の登録・元通知の受領または拒絶を混同しない。継続後にも旧登録の事実は保持し、有効な判定は最新の該当ラウンドから選ぶ。

<a id="a4"></a>
### A4　Git公開、Task完了、手動の復旧

候補object生成、branch ref公開、Taskの完了は独立した段階である。元branch・単一親・tree・候補commitとref transactionの結果、Taskの完了revisionと実行所有権を既存のGit/完了writerで突合する。手動の登録・完了も同じ効果を残す。ref公開済み・Task未完了なら、既存の条件が成立する場合に完了の末尾だけを進める。未決の公開を「無変更」や「何もしていない」と扱わない。完了済みなら元の成功を返し、同じopen Taskのつもりで次を作らない。旧レビューが否決だった事実は、新しい対象のGit更新を拘束しない。実際の未決のref操作は拘束する。

## 親への通知

<a id="n1"></a>
### N1　修正案内の根拠と本文

通知の受取人は元の親一人。まず元の段階・枠ごとの事実と行動を決める。次に、現在も同じ対象・ラウンドで、修正の根拠がある場合にのみ「原因と本来の条件を特定し、今回のTask内で同じ条件を使う別の入口・状態を見直し、修正結果を確かめてから再レビューする」を添える。登録済みなら有効なnative判定、未登録なら発行済みの枠・turn・保存記録に一致する物理原本が根拠となる。どちらも初回の本文作成時だけでなく、最後の親読取り**後**の送信予約で確認する。複数枠のうち一つを失っても別の有効な根拠があればその根拠から判断する。

全体形式でも登録未開始の場合がある。収集権限の撤回後に許可された既存結果の読取りと通知は、新しい回収・登録を許可しない。未登録原本の消失・置換、修正判定の失効、passだけなら、他に根拠がなく配送可能な枠通知は**案内のみ省略して一度送る**。対象/ラウンドそのものの失効で最終化結果を送る権限を失った場合は配送を中止する。枠別の既発行の対処通知を引き続き送れる場合とは区別する。全文・コンパクトと、全枠・部分的な結果は別軸。実際の本文に修正事実と対象Receipt IDsが残った場合だけ、初回修正根拠の証明を記録する。未登録の助言は登録の証明にならない。

共有する `_finalization_notice` は与えられた正規の結果、修正事実、送信枠に合わせて本文・識別headerを組み立てる。登録済み結果に対する既存の修正案内は両callerで維持する。委任した未登録枠の案内を追加／省略する判断は、委任workerが自分の根拠を送信予約直前に精査して渡す。共有rendererが委任offer・launch journalを探したり、managed waitの結果を委任枠の判定で上書きしたりしない。managed waitの元要求・ラウンド・必要なcontinuation・タイマー削除・既存の一回限りの送信意図は元のworkerが確認する。両者は本文描画から送信権を取得できない。[両経路の共有rendererと照合](../../../task-governance-tool/scripts/task_governance_tool/review_wait_runtime/managed_host.py)・[managed waitの最終化](../../../task-governance-tool/scripts/task_governance_tool/review_wait_runtime/managed_direct.py)・[委任側の呼出元](../../../task-governance-tool/scripts/task_governance_tool/review_wait_runtime/delegated_verification_host.py)

<a id="n2"></a>
### N2　配送の許可、読み直し、期限

元親の終端かつidleなturnをdispatch lease下で再確認した後、shutdown、deployment・project binding、通知権限、準備・Task・ラウンド、Git ignoreの有効性、必要な原本と運用journalを照合する。初期Packet・原本・sidecarの一括読取り、個別fallback、送信直前のどこであっても、同一観測中に確定したignore対象外は**通知全体を拒否し、意図も消費しない**。後から別パスで成功しても消さない。一時的なSQLite競合、ignore照会不能、親の変化はleaseと読取りを解放し、期限と権限が許す間に同じ操作を再観測する。許可の撤回・変更先への誤配送・未終了のhelperを単なる本文の省略へ変換しない。

照合する資料は通知の出所で決まる。共通するのは元操作の認証済みの要求（委任ではoffer、managed waitでは元の待機要求）・親turn・現在の配送権限・期限・未消費の送信意図。Runnerの起動/検証失敗や、Git照会不能の既存期限に達した**準備公開前の固定通知**には、発行されたPacket・枠・原本・ラウンドがない。元試行の実際の失敗段階を使い、この種の通知で存在しない資料や、その資料についてのGit ignore成功を要求しない。発行済み資料を読む全体・部分通知の場合に、その資料について上記のパス・許可・根拠を照合する。

根拠を得たTask・登録・準備・launch/collectionの関連snapshotを送信意図の非待機commitまで保持する。OS上の原本は既存の物理ファイル読取りと同一性照合、発行済みパスと保存digestを使う。設計の判定境界は**最後の親読取り後の有効性確認とローカルの意図確定**。外部host処理完了までのファイル不変性やSQLiteとの分散トランザクションは仮定しない。長いhost照会・送信・backoffの間は業務DBの取引を保持しない。意図のcommit後、hostを呼ぶ直前にもshutdownと単調期限を判定し、期限到達を含めて呼び出さない。

<a id="n3"></a>
### N3　一度だけの送信と受領

親・通知ID・元turnと実際の本文選択を束縛して、一回限りの送信意図を保存する。予約を新規に獲得した呼出しだけがhostへ送る。保存前にロールバックが確認できた競合なら現状態を再読して再試行できる。commit後の停止・期限切れ・応答消失・曖昧なcommitは「未送信が確定した新規意図」へ戻さない。送信意図上の本文で元親の後続turnの構造化受領と照合する。受付済み・拒絶・送信結果不明・受領確認済みは別々に保持する。送信後のローカル書込みだけが競合したら、返った結果の記録だけを回復し、送信を繰り返さない。

保存するのは既存の有界なID・段階、実際に含めた修正案内・登録IDの証明、および受領を観測できた場合のturn UUIDである。送信時の可変本文・識別headerを保持するセッションが、元親で送信前turnより後にある正規の送信ツールの構造化イベントを照合する。非短縮なら外側のenvelopeと送信内容の完全一致が必要。ホストによる短縮表示でも、元親・通知・Task・対象すべての識別headerを含むこと、表示が期待する外側のenvelopeを含むUTF-16接頭辞と一致し表示上限の長さに達すること、ホストの `originalChars` が期待する全体のUTF-16長と一致して表示上限を超えることを満たせば、通知と受領turnの対応が確定する。A1で受領が必要な分岐でもこの受領を利用できる。見えなかった本文末尾の内容は別途証明が要る。元セッションを失い照合できない場合、通知IDのみ、再構築した可変本文、prefixまたは長さの不一致は受領未確認を保つ。以前に正規に確定した受領は保持する。固定失敗通知の読取り復旧は既存の許可条件に従う。いずれも再送は0回。

## 保存、照会と実装範囲

<a id="s1"></a>
### S1　Setup、互換性、退避と復元

現行の正本はschema 39。後続単位で明示Setupする場合だけ、対象Taskを既存のJSON明細から探す式索引を2本追加する。第1は `idx_review_dispatch_entry_task`、`review_collection_dispatch_entries(json_extract(entry_json,'$.task_id'))`。第2は `idx_review_collection_source_task`、`review_collection_sources(json_extract(basis_json,'$.execution_basis.task_id'))`。DBを識別する正規のversion・marker・catalog・fingerprintを両版で検証する。成功すると40、再実行は同一、失敗は39の行・schema・履歴を原子的に保つ。旧版の不正なdispatch、欠損・異型索引、壊れたsourceを「以前からあった」と承認しない。既存ファイルの配置・既存記録・公開JSONを保ち、通常の受付では移行しない。[現行の保存契約](../../database-specification.md#current-schema-v39-persistence-contract)・[Setupとバックアップ](../../setup-state-design.md#setup-doctor-backup-and-maintenance)

<a id="s2"></a>
### S2　関連記録だけを読む

予約・T1ごとに共有フォルダー直下の**名前**を各1回列挙し、その一覧を同じ判定内で使う。名前から特定した該当する親・Task・世代だけの内容を開く。同名違い、欠損DBのcompanion、世代の空白・末尾、当該Taskの同世代の復元を捨てない。Task IDで検索できる二つのnative経路に加え、Manifest/Referenceからも独立に発見する。正しい検索条件を外側だけに付けて内側の結合・相関サブクエリで全履歴を繰り返し読まない。ディレクトリー名の列挙費用は総数に依存する。要求は無関係な実ファイルのopenや全Taskの明細走査を各世代で繰り返さないこと。複数の本物の先行操作の突合に必要な処理は残す。

今回採用するのはschema40の**同一SQLite接続・同一snapshot内の一括照合**である。該当TaskのManifest/Reference、Runner graph、旧所有者と配置履歴をまとめて取得・検証し、同じsnapshot内の世代別readerが使う。独立の起点、逆向きのID関係、重複・異常の検査は維持する。chunkを証明できなければそのchunkの結果を再利用せず、既存の世代別readerへ戻して元の拒否理由・順序を保つ。scope終了、書込み、取引境界、factoryやnative実行条件の変更後には結果を使わない。予約と認証済みT1はどちらも**全ての関連旧世代を再確認**し、確定直前にはfreshなsnapshotと別scopeで再照合する。世代別の物理原本・後続効果・権限と手動経路の判断は変えない。[現行の実装責務](../../runner-execution-design.md#delegated-verification-worker)

nativeの候補探索では `project_id,task_id,target_generation` で範囲を限定し、Manifestの `idx_artifact_manifests_target` とReferenceの `idx_evidence_reference_runner_generation` を独立の起点にする。Runnerがなくても残る記録を拾い、同世代追加、単独Receipt、従来形式の登録、継続・復旧と孤立根拠を全再照合で検出する。既存writerの先行要再照合markerと公式復元の先行失効は保持するが、それだけで呼出し間の不変を証明したとは扱わない。最大世代、短命な接続間のSQLite `data_version`、ヘッダー値、mtimeの一致で古い世代を省略しない。[ManifestとReferenceの保存](../../../task-governance-tool/scripts/task_governance_tool/evidence_repository.py)・[Runnerの書込み](../../../task-governance-tool/scripts/task_governance_tool/verification_runner_repository.py)・[世代別Reference索引](../../../task-governance-tool/scripts/task_governance_tool/schema_runner_lookup_indexes.py)

**呼出しをまたぐ旧世代の再読省略は、利用者判断により明示的に延期する。** 旧roundの照合済み事実とnative・物理の連続性を結び付ける運用索引は今回有効にしない。native feedだけではSQL外変更を覆えず、OS変更履歴を読めることもopen handle下の全native変更の帰属証明ではない。短命な予約CLIとT1の双方で、追加権限・常駐サービス・一括書込み禁止を前提にせず安全で安い証明を得る方法が未確立なためである。schema41試作、連続性の追加調査、実DB移行は今回の製品差分から除外する。

延期部分を再開するには、元offer/round、対象・契約・実行・配置、共有・逆向き依存、不存在の検索範囲を照合結果と同じsnapshotへ結び付け、native行と物理原本・名前空間の両方を前回から継続観測できる根拠と取得・維持費用を示す必要がある。未登録原本や未決を短縮せず、復元・再起動・イベント欠落・同名再出現・companion・外部変更を否定できなければ全再照合へ戻す。過去の合否やworkerのメモリだけを予約の証明にはしない。将来の再利用・schema変更には別の採用判断とその範囲の検証・レビューを要し、今回の一括照合の合格へ読み替えない。

判断の検証資料は開発環境の`build/verification/redelegation-08/`以下に保全する。schema40比較は`batch-experiment-01/batch-comparison-result.json`と同`.md`、連続性の成果・限界は同ディレクトリーの`continuity-observations-summary.json`、schema41の限定機構は`schema41-experiment-01/result-ja.md`、実入口の全再照合復帰は`actual-entry-02/result-ja.md`、G42の根拠・費用と非実施範囲は`g42-certificate-feasibility-01/result-ja.md`を参照する。これらは実験資料の所在であり、正式な現行仕様や配布物ではない。元記録のhash・採用差分との対応と実行状態はTask `tg_task_640e4096143e9a3c`の公開CLIの記録へ残す。SQL処理量の削減を、旧世代の再訪削減、実時間短縮、延期した性能目標の達成とは報告しない。

<a id="i1"></a>
### I1　統合で確認する結果

最終段階で見るのは親の標準入口から到達した実際の試行、枠、登録、通知、GitとTaskの結果。実装単位・旧契約の割当・副作用の回数・第51世代の反例を[検証計画](verification.md)に記す。

確認できたレビュー回答は75件、指摘は延べ174件（High 13、Medium 124、Low 37）。世代順の内訳は回答40・14・21件、指摘72・68・34件である。元データが欠けていて指摘数を確定できない世代や枠がある。添付の表では未実施、原本欠損、回答があっても判定不能、正式登録の未確認を別々に記載した。表内の `build/`、`.tmp-…` とチャットへのリンクは開発環境で保全した証跡の所在。設計と各反例の期待結果は表本文から読める。[第1〜19世代](evidence-g01-g19.md)・[第20〜36世代](evidence-g20-g36.md)・[第37〜51世代](evidence-g37-g51.md)

<a id="h1"></a>
### H1　今回の設計と既存の別課題

明示的に同じ差分の再レビューを開始する操作は `tg_task_b12a9ee77357bbf1`。その操作の**後**に変更済みの次対象を受け付ける判断はA1/A3に含む。通常の検証失敗から親が復旧した後の旧通知受領は `tg_task_49686e91dee758cf`、既予約のディレクトリー名の案内は `tg_task_3acc306c1873bbba`。既存の保存可能範囲を超える世代値とcommit件名予約の整合は `tg_handoff_98a86bcaa33e754a`。今回の正常な入力の回帰が示された場合は当該単位で扱う。新要件には、どの既存受入条件から外れるか・影響・宛先を記録する。
