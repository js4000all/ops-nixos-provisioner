# Ubuntuワーカー構築の補足

通常の作業順序と実行コマンドは [READMEのワーカー構築フロー](../README.md#ubuntuワーカーの構築) を参照してください。管理PCの初回構築は [Getting Started](getting-started.md)、継続構成管理は [Ansible README](../worker/ubuntu/ansible/README.md) を参照してください。

## ISO取得・検証

Ubuntu Server 26.04.1 LTS (amd64) のISOは `/var/lib/ubuntu-images/ubuntu-26.04.1-live-server-amd64.iso` に保存されます。URLとSHA256は `provisioner/ubuntu/iso.nix` で固定し、[Ubuntu公式SHA256SUMS](https://releases.ubuntu.com/26.04.1/SHA256SUMS) と照合しています。

取得サービスは手動起動専用です。OS起動時・rebuild時・定期タイマーでは実行されません。保存済みISOのSHA256が一致すれば再利用し、不一致または未取得の場合は再ダウンロードします。検証成功後にファイルを配置します。ISOはNix StoreとGitの管理対象外です。

```sh
systemctl status ubuntu-iso-fetch.service
journalctl -u ubuntu-iso-fetch.service
```

## HTTP配信

`provisioner/ubuntu/http.nix` でnginxを有効化し、取得済みISOだけをHTTP公開します。ISO配信とNoCloud seed配信は別モジュールです。ポート80はLAN内に限らずc0に到達可能なネットワークからアクセスできるため、ネットワーク境界の設定に注意してください。

既存ISOの読み取り権限はsystemd-tmpfilesで調整し、ISO取得サービスによる新規取得・再検証時にも設定します。

```sh
systemctl is-active nginx
curl -I http://c0.local/ubuntu/ubuntu-26.04.1-live-server-amd64.iso
curl -r 0-1023 -D - -o /dev/null http://c0.local/ubuntu/ubuntu-26.04.1-live-server-amd64.iso
```

HEAD要求は `200 OK`、範囲取得は `206 Partial Content` を想定します。ISO未取得ならREADMEのステップ1を実行してください。ISOの公開対象は正確なURLだけで、ディレクトリ一覧や他のファイルは公開しません。

## PXEブート資材とPixiecore

対象PCはLegacy BIOSでPXEを有効化し、既存ルーターがDHCPを担当する構成です。PixiecoreはProxyDHCP（`--dhcp-no-bind`）で起動し、既存DHCPによるIP払い出しを変更しません。

準備サービスはISOのSHA256を検証し、`casper/vmlinuz` と `casper/initrd` を `/var/lib/ubuntu-pxe/current/` に展開します。対応するハッシュと資材が揃っていれば再利用します。ISO取得・資材準備・Pixiecore起動は手動で、OS起動時やrebuild時に自動実行されません。

Pixiecoreはカーネルとinitrdを配布し、インストーラーにISOとseedのURLを渡します。URLにはサービス起動時に `myHost.primaryEthernet` から取得したIPv4アドレスを使い、mDNSに依存しません。IPアドレスが変わった場合は、実行中のインストールに注意してPixiecoreを再起動してください。

ファイアウォールではUDP 67・69・4011、TCP 64172を許可しています。Pixiecore稼働中は同一LANの他のPXEクライアントにも応答し得ます。

```sh
systemctl status ubuntu-pxe-prepare.service
journalctl -u ubuntu-pxe-prepare.service
systemctl status ubuntu-pxe.service
journalctl -u ubuntu-pxe.service -f
```

資材準備はISOに依存します。PXE起動は資材とseedの存在を確認し、不足時は先行操作を促しますが、ISO本体の存在・整合性を起動時に直接検証する仕組みはありません。

## NoCloud seedとAutoinstall

ホスト名の指定ごとにNixOSをrebuildする必要はありません。1台ずつ処理します。ホスト名は小文字英字で始まる英数字・ハイフン（最大63文字、末尾ハイフン不可）です。ワーカーの命名規則は `w1`、`w2`、…です。

初期設定は英語ロケール、日本語キーボード、Asia/Tokyo、chrony、Avahi、有線DHCP、`user1`（パスワードロック・パスワードなしsudo）、rootログイン禁止、SSH公開鍵認証のみです。seed生成時に管理PCの `/home/user1/.ssh/id_ed25519_provisioner.pub` を注入します。ワーカーアクセスにはリポジトリの `ssh/authorized_keys` を使用しません。ユーザー等の設定はcloud-initの初回起動時に反映されます。

```sh
systemctl status provisioner-ssh-keygen.service
curl -fsS http://c0.local/ubuntu/autoinstall/user-data
curl -fsS http://c0.local/ubuntu/autoinstall/meta-data
```

**破壊的操作:** インストール対象ディスクが1台だけあり、USBメディアは接続されていないことを前提とします。`storage.layout.name = direct` と `interactive-sections: []` により確認なしで対象ディスク全体を消去し、`shutdown: reboot` でインストール後に自動再起動します。内蔵ディスクをデフォルト起動先にして、Boot Menuから一度だけPXE起動してください。PXEサーバは自動停止せず、seedも自動削除されません。

進捗は対象PCの画面、対象PCの `/var/log/installer/`、c0のnginxアクセスログで確認できます。

```sh
sudo tail -n 50 /var/log/nginx/access.log
```

## 初回起動後の確認

c0のuser1からSSH接続し、ホスト鍵を確認・信頼した上で、次のように確認します。

```sh
ssh w2.local 'hostnamectl; timedatectl'
ssh w2.local 'cloud-init status --wait'
ssh w2.local 'python3 --version && sudo -n true'
ssh w2.local 'systemctl is-active chrony avahi-daemon ssh enable-wol'
```

これらは手動確認です。自動Bootstrap完了判定とprovision CLIは未実装です。Ansibleの適用・冪等性確認・既存ワーカーの鍵移行については [Ansible README](../worker/ubuntu/ansible/README.md) を参照してください。
