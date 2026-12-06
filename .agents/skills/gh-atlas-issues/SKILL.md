---
description: 計画を親子Issueに分ける、既存のGitHub Issueを整理する、必須の依存関係と理由を登録する依頼に使う。gh-atlasで親子カードと依存の矢印を確認できる形に整える。
metadata:
    github-path: skills/gh-atlas-issues
    github-ref: refs/heads/main
    github-repo: https://github.com/kazuhideoki/gh-atlas
    github-repo-id: "1475592433"
    github-tree-sha: 897df40fb35e918efa93cd43de62a9cf18bc6f20
name: gh-atlas-issues
---
対象リポジトリと既存Issueを確認し、そのプロジェクトの起票規約に従う。相談・案だけの依頼には、各Issueの目的、親子、必須の前提とその理由を提示する。作成・更新を依頼された範囲でGitHubに反映する。

- 親子は成果を構成する作業のまとまりとして扱う。GitHub標準のsub-issuesに子を登録する。
- 後続作業に先行作業の成果が必要なとき、後続Issueのblocked-byに先行Issueを登録する。単なる推奨順序は本文に記す。
- 依存理由は後続Issue本文に次の形式で記す。先行Issueごとに1項目、理由は500文字以内。同一リポジトリは番号、別リポジトリはIssueの完全なGitHub URLを使う。既存本文と他の依存理由を保ち、同じブロックの対象項目を更新する。

```markdown
<!-- task-map-dependency-notes:v1:start -->

## 依存理由

- #123: 調査で確定する入力形式を使って実装するため。

<!-- task-map-dependency-notes:v1:end -->
```

保存後はIssueと標準の関係を再取得し、親子、依存の向き、理由を確認する。一部だけ成功した場合はIssueリンクと未反映の関係を示す。再試行時は既に作成したIssueを使う。新しく起票した Issue は未着手のままにし、作業を始めるときに GitHub Issue ステータスを In progress に進める。
