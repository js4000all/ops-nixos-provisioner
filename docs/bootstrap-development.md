# Bootstrap 開発

第1の実装段階はセッション情報と cloud-init phone_home 形式の通知受信のみを扱います。通知受信は Bootstrap Ready を意味しません。SSH、Ansible、seed、PXEとの統合は後続PRです。

静的なNix定義は従来どおり provisioner/ubuntu/ に置き、Pythonは src/provisioner/ubuntu/ に分離します。bin/bootstrap.py はソースツリーの薄い起動ラッパーです。

## ローカルテスト

Python 3.12、標準ライブラリのみ。管理者権限、NixOS、ワーカーは不要です。

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 bin/bootstrap.py --help
python3 bin/bootstrap.py listen-local w2 --timeout 60
```

listen-local はループバックの空きポートだけで待ち受け、模擬POSTのためにURL、hostname、instance_idを端末に明示します。通常のAPIログにはトークンを出しません。ローカル診断の出力は例外です。

別端末から表示された値を指定して通知を模擬できます。KEY_FILEにはOpenSSH Ed25519公開鍵ファイルを指定します。

```sh
curl --fail -X POST "$CALLBACK_URL" \
  --data-urlencode "hostname=w2" \
  --data-urlencode "instance_id=$INSTANCE_ID" \
  --data-urlencode "pub_key_ed25519@$KEY_FILE"
```

公開鍵ファイル末尾の改行は取り除いてください（例えば公開鍵をシェル変数に読み込み、--data-urlencode "pub_key_ed25519=$HOST_KEY" とする）。正常通知で待受は終了します。タイムアウトは非ゼロ終了です。

## 信頼境界

トークンは256ビットの乱数から生成し、セッションIDとは分離します。HTTP seedに埋め込んだトークンを第三者が取得できる現行LANでは、厳密なワーカー認証にはなりません。受信する公開鍵は構文を検証するだけで、ホストの正当性を保証しません。実機との統合時はこの制約を考慮し、通知だけで永続known_hostsを書き換えないこと。現時点で受信サーバは運用環境に組み込まれていません。
