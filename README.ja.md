# kuroko 2

[English](README.md) | 日本語

kuroko 2 は、PowerPoint や Excel で描いた図やグラフを LaTeX から読み込める PDF として保存するためのツールです。

- 使い方
    - [Web 版](https://shioyadan.github.io/kuroko2/)
        - 上記リンクをブラウザで開くだけで使用できます。PDF への変換は手元のブラウザ上に完全に閉じて行い、一切外部サーバー等とは通信しません。
    - [オフライン版](https://shioyadan.github.io/kuroko2/kuroko-latest.tar.gz)
        - ダウンロードしたファイルを展開し、`kuroko-latest/index.html` を開いてください。
- 特徴
    - 図形や文字をベクターのまま保存するので、拡大しても鮮明です。影などの効果は画像として保存される場合があります。
    - Overleaf へのアップロード機能を使うためにはオフライン版が必要であり、ローカルで動作する git コマンドを介して行います。この場合のみ、ローカルで立ち上げたサーバーと通信します。


## 使い方

1. Chrome または Edge で [kuroko 2](https://shioyadan.github.io/kuroko2/) を開きます。
    - ブラウザの制約により，現在 Firefox ではペーストがうまく使えません。
2. PowerPoint や Excel で図を選択し、コピーします。
3. kuroko 2 に戻り、Ctrl+V（Mac では ⌘V）を押すか、Paste Objects をクリックします。
4. PDF のプレビューを確認し、Save PDF または Ctrl+S / ⌘S で保存します。
    - フォントが不足している場合は、代替フォントのプレビューを確認するか、Add fonts… から元のフォントを読み込みます。


### Overleaf と接続する

オフライン版を `kuroko2.sh` から起動すると、生成した PDF を Overleaf のプロジェクトにアップロードしたり、プロジェクト内の PDF をプレビュー・ダウンロードしたりできます。Python 3 と Git が必要です。

ターミナル（Windows では WSL）で以下のコマンドを実行し、表示された URL を `#` 以降も含めてブラウザで開いてください。URL には起動ごとに変わる接続キーが含まれるので、他の人に共有しないでください。

```sh
curl -fLO https://shioyadan.github.io/kuroko2/kuroko-latest.tar.gz
tar -xzf kuroko-latest.tar.gz
./kuroko-latest/kuroko2.sh
```

PDF を作成したら、Upload to Overleaf をクリックし、プロジェクトの Git URL を入力します。ローカルの Git で認証済みなら、そのまま Connect を押してください。認証が必要な場合は、[Overleaf のアカウント設定](https://www.overleaf.com/user/settings)で発行した Git 認証トークンを専用の欄に入力してから Connect を押してください。

プロジェクト内に似た図があると、保存先の候補が表示されます。保存先を選び、Upload PDF を押します。上書きする場合は、パスとプレビューを確認してから Replace PDF を押してください。

入力したトークンは、この PC 内で HTTP（暗号化なし）を使って起動スクリプトに渡されます。Git がメモリ上に保持するトークンは、最後の使用から 8 時間後、またはスクリプトの終了時に消去されます。Overleaf との通信には HTTPS を使います。

ブラウザからトークンの保存を提案された場合は、`kuroko2.localhost` のユーザー `git` として保存できます。保存履歴や、保存先の推定に使う PDF のサムネイルもブラウザに残ります。

## 制約・困ったとき

- Windows から WSL に保存する場合: Chrome のファイルアクセス制限により、保存を確定しても WSL フォルダーへのアクセスが拒否されることがあります。Windows 側のフォルダーに保存して WSL にコピーするか、Download PDF instead を試してください。


## ソースからのビルド

通常は [Web 版](https://shioyadan.github.io/kuroko2/)または[オフライン版](https://shioyadan.github.io/kuroko2/kuroko-latest.tar.gz)をご利用ください。
ビルドや開発については [開発者向け文書](docs/development.md)を参照してください。


## ライセンス

Copyright (C) 2020–2026 Ryota Shioya

[3-Clause BSD License](LICENSE.md) で公開しています。
同梱ライブラリのライセンスは [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) とアプリ内の メニュー → About kuroko 2 → Licenses に記載しています。Microsoft のフォントは同梱していません。
