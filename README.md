# ops-nixos-provisioner

NixOSベースの管理PC `c0` の初期構築・運用設定です。OS構成はFlakesで、ディスク構成はdiskoで管理します。

**初めて構築する場合:** [Getting Started — 管理PCの初回インストールからUbuntu対象PCのPXE起動まで](docs/getting-started.md) を参照してください。

**今後の整備計画:** [Provisioning Roadmap](docs/roadmap.md) に残課題とマイルストーンを整理しています。

## 構成の責務分離

- `controller/`: 管理PC `c0` 自身の静的なNixOS/disko構成
- `provisioner/ubuntu/`: UbuntuワーカーのISO、HTTP、PXE、Autoinstall配信・準備機能
- `worker/`: ワーカーの継続構成管理。`worker/ubuntu/ansible/` にUbuntuワーカー向け共通roleとPlaybookを配置
- `install.sh`: 公開済みBootstrap URLを維持する管理PCインストーラー。実機固有の`hardware-configuration.nix`、`network-local.nix`、`boot-local.nix`は引き続きリポジトリ直下に生成される

`c0`にはNixOS構成を通じてPython 3とAnsibleが導入されます。Ubuntuワーカーの継続設定には[Ansible Playbook](worker/ubuntu/ansible/README.md)を利用できます。管理PCの`user1`所有の専用SSH鍵は`provisioner-ssh-keygen.service`で用意し、Autoinstallのシード生成時に公開鍵を注入します。既存ワーカーの鍵移行手順はPlaybookのREADMEを参照してください。`provision` CLIは未実装です。移行・検証については[第一段階の設計メモ](docs/m1-layout.md)を参照してください。

## 初期構築

対象PCでNixOS Minimal ISOを起動し、有線LAN（DHCP）でネットワークに接続します。インストールには別の管理PCやNixツールを用意する必要はありません。

**注意: インストール先ディスクのパーティションとデータはすべて消去されます。**

```sh
curl -fL https://raw.githubusercontent.com/js4000all/ops-nixos-provisioner/main/install.sh -o /tmp/install.sh
sudo bash /tmp/install.sh
```
もしくは、
```sh
curl -fL https://x.gd/S7bSj -o /tmp/install.sh
```

`install.sh` は `main` のリポジトリを取得し、ロック済みの依存関係を利用してインストールします。事前に `flake.lock` がGitへコミットされている必要があります。

### 前提条件・処理内容

- 64GiB超の非USB・非リムーバブルなインストール対象ディスクが**ちょうど1台**
- 物理有線NICが**ちょうど1つ**
- 対象ディスク全体をGPTで初期化（暗号化・swapなし）
- UEFI: ESP 1GiB + ext4 root、systemd-boot
- Legacy BIOS: BIOS boot 2MiB + ext4 root、GRUB

スクリプトはディスク・NIC・起動方式を自動検出し、インストーラーが使用中のディスクと推定される場合には初期化を拒否します。diskoがパーティション作成・フォーマット・マウントを行い、その後 `nixos-install` でOSを導入します。パーティション作成は破壊的操作です。

`hardware-configuration.nix` は `nixos-generate-config --no-filesystems` で実機生成します。NIC名と起動方式・ディスクデバイスは `network-local.nix`、`boot-local.nix` に生成します。これらのファイルはGitHub上の共通ブランチではGit管理外ですが、インストール時に対象PC専用の `c0-local` ブランチへローカルコミットします。GitHubにはpushしません。

## 通常運用

インストール後、`ssh user1@c0.local` で公開鍵認証して接続できます。初期構築時に `/etc/nixos` の作業コピーには `c0-local` ブランチが作成され、生成された実機設定だけがコミットされています。上流は `origin/main` です。管理PC自身で次の操作を実行します。

```sh
cd /etc/nixos
sudo git status -sb
sudo git pull --rebase
sudo nixos-rebuild dry-build --flake .#c0
sudo nixos-rebuild switch --flake .#c0
```

`git pull --rebase` は `origin/main` の新しいコミットの上にローカル専用コミットを再適用します。ローカル設定はGit追跡済みなので通常のGit flake（`.#c0`）で評価できます。ローカルGit設定では `pull.rebase=true`、`push.default=nothing` に加えてpush先を無効なURLへ設定し、誤pushを防ぎます。ローカルコミットはGitHubには存在しないため、実機固有の完全なflake構成をGitHub上のコミットだけから再現することはできません。

rebaseが競合で停止した場合は競合を解消して `sudo git rebase --continue`、または `sudo git rebase --abort` を実行し、完了するまではrebuildしないでください。`git status` で未コミット変更が残っていないことを確認して更新します。通常の `nixos-rebuild switch` はディスクの再パーティション・フォーマットを行いません。ディスクを初期化するのはインストーラーでdiskoを明示実行したときだけです。

インストール時のcloneは `--no-single-branch` を指定するため、後からGitのブランチを切り替えられます。

## Ubuntuワーカーの構築

構築済みの管理PC `c0` からワーカー `w2` を初期構築し、Ansibleで構成管理する現行の手順です。特記がない限りc0の `user1` で実行します。1台ずつ作業し、`provision` CLIと自動Bootstrap完了判定はまだ未実装です。

```mermaid
flowchart TD
    A["1. ISO取得・検証"] --> B["2. PXEブート資材抽出"]
    K["管理PCの専用SSH鍵"] --> C["3. ホスト別NoCloud seed生成"]
    B --> D["4. PXEサーバ起動"]
    C --> D
    D --> E["5. ワーカーを一度だけPXEブート"]
    E --> F["6. インストール・初回起動完了を手動確認"]
    F --> G["7. PXEサーバ停止"]
    G --> H["8. Ansible Playbook適用"]
```

**注意:** Autoinstallは対象ディスクを確認なしで消去します。対象PCの内蔵ディスクは初期化してよい1台のみとし、インストール用USBを外し、通常の起動先を内蔵ディスクにしてください。PXE待受中は他のPCにも応答し得ます。

1. ISO取得・検証（取得済みでSHA256が一致すれば再利用）

   ```sh
   sudo systemctl start ubuntu-iso-fetch.service
   ```

2. ISOからPXEブート資材を抽出（準備済みなら再利用）

   ```sh
   sudo systemctl start ubuntu-pxe-prepare.service
   ```

3. ホスト名を指定してAutoinstall用NoCloud seedを生成（専用SSH鍵が必要。ISO取得・資材抽出とは独立）

   ```sh
   sudo ubuntu-autoinstall-select w2
   ```

4. PXEサーバ（Pixiecore）を起動

   ```sh
   sudo systemctl start ubuntu-pxe.service
   systemctl status ubuntu-pxe.service
   ```

5. ワーカーPCの電源を入れ、Boot Menuから今回だけLegacy BIOSのPXE起動を選択（c0でのコマンド操作なし）。Autoinstall後は内蔵ディスクから自動再起動します。

6. 初回起動後、SSHホスト鍵を確認・信頼し、インストールと初期設定の完了を手動確認

   ```sh
   ssh w2.local 'cloud-init status --wait'
   ssh w2.local 'python3 --version && sudo -n true'
   ```

   対象PCの画面も確認してください。SSH到達だけでは今回のインストールが完了した保証にはなりません。

7. PXEサーバを停止

   ```sh
   sudo systemctl stop ubuntu-pxe.service
   ```

   Pixiecoreは自動停止しません。再PXEによる再インストールを避けるため、必要に応じて最初のPXEブート成立後に先行停止しても構いません。失敗・中断時も停止してください。

8. Ansibleで到達確認し、common roleを適用

   ```sh
   cd /etc/nixos/worker/ubuntu/ansible
   ansible -i 'w2.local,' all -m ansible.builtin.ping
   ansible-playbook -i 'w2.local,' playbook.yml --diff
   ansible-playbook -i 'w2.local,' playbook.yml --diff
   ```

   最後の再実行で `changed=0` を確認します。現行Playbookはcommon roleのみを適用します。

ISO・HTTP配信・PXE・NoCloudの仕様、ログ確認、トラブルシューティングは [Ubuntuワーカー構築の補足](docs/ubuntu-provisioning-details.md) を参照してください。管理PCの初回構築は [Getting Started](docs/getting-started.md)、Ansibleの詳細は [Ansible README](worker/ubuntu/ansible/README.md) に記載しています。

## 依存バージョンの管理

`flake.nix` は `nixpkgs` と `disko` を定義し、`flake.lock` が使用リビジョンを固定します。依存関係を意図せず更新しないよう、ロックファイルもGit管理します。

GitHub Actionsの **Update flake.lock** を手動実行し、対象ブランチと操作を選択できます。

- `lock`: 既存のロックを基本的に維持しつつ、不足する入力を解決
- `update`: 依存入力を新しいリビジョンに更新

workflowは変更がある場合に限って、選択したブランチへ `flake.lock` をコミットします。依存更新後は差分とNixOSのビルド・動作を確認してから適用してください。

## 構成ファイル

- `flake.nix` / `flake.lock`: NixOS構成のエントリーポイントと依存固定
- `controller/configuration.nix`: SSH、mDNS、WoL、ブートローダーなどのOS設定
- `controller/disk-config.nix`: diskoのディスク宣言とファイルシステムのマウント設定
- `install.sh`: 初期構築の実行制御と実機固有情報の生成
- `provisioner/ubuntu/iso.nix`: Ubuntu Server ISOの手動取得・SHA256検証
- `provisioner/ubuntu/http.nix`: nginxによるUbuntu Server ISOのHTTP配信
- `provisioner/ubuntu/pxe.nix`: Legacy BIOS向けPixiecore起動・ISOからの起動ファイル準備
- `provisioner/ubuntu/autoinstall.nix`: ホスト名別NoCloudシード生成・HTTP配信（SSH・ユーザー・時刻同期・mDNSの初期設定）
- `hardware-configuration.nix` / `network-local.nix` / `boot-local.nix`: インストール時に生成し、実機専用のローカルGitコミットでのみ追跡する設定
- `docs/local-host-config.md`: ローカルブランチ運用上の制約と今後の検討課題
