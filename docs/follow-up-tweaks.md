メインの作業が一段落したら実施したい微調整のリストです。

- 管理PC上でのブランチ名 `c0-local` のホスト名依存を排除したい。
- Autoinstall の `packages` に `python3` を明示し、Ansible 適用前の依存関係を保証したい。
- Bootstrap 完了判定では、権限昇格を有効にした Ansible の `ansible.builtin.ping` に加え、Python 3 の実行と `sudo -n true` を個別に検証し、失敗原因を切り分けられるようにしたい。
- SSH ホスト鍵の初回登録と、同一ホスト名で再インストールした場合の鍵更新手順を整備したい。既存のホスト鍵検証は維持する。
- `docs/roadmap.md` に Ansible 導入済みの現状と、Bootstrap 完了判定を先行する最新の実施計画を反映したい。
