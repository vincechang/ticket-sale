# 議題追蹤：本機 Markdown

每個功能使用一個 `.scratch/<feature-slug>/` 目錄。技能要求「發布到議題追蹤器」時，依文件類型寫入下列路徑，並按需建立目錄：

- 規格：`.scratch/<feature-slug>/spec.md`。
- 實作工作單：`.scratch/<feature-slug>/issues/<NN>-<slug>.md`。每張單獨立一檔，在該功能內從 `01` 起依序編號。

在實作工作單開頭以 `Status:` 記錄[分流標籤](triage-labels.md)，例如 `Status: needs-triage`。留言依時間順序附加在檔末的 `## Comments` 下。

技能要求「讀取工作單」時，直接開啟指定路徑；若只提供編號，就在該功能的 `issues/` 內查找。

## 使用 /wayfinder 時

- 每項探索的地圖放在 `.scratch/<effort>/map.md`，記錄筆記、已做的決定與待釐清的問題。
- 每個問題獨立放在 `.scratch/<effort>/issues/<NN>-<slug>.md`，從 `01` 起編號。內文寫明問題，`Type:` 填 `research`、`prototype`、`grilling` 或 `task`。
- 有前置工作時，在檔案開頭列出 `Blocked by: 01, 02`。列出的工作單全部成為 `resolved` 後，才可認領。
- 從未完成、未受阻且未被認領的工作單中，選編號最小的一張。開始前先寫入 `Status: claimed` 並存檔。
- 完成後把答案附加到 `## Answer`，改為 `Status: resolved`，再將結論摘要與工作單連結加到地圖的 `## Decisions so far`。
