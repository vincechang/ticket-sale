---
version: 1
slug: "ticketing-web-py"
primary_target: "ticketing/web.py"
related_targets: ["ticketing/features/orders.py","ticketing/features/waitlist.py","ticketing/features/capacity.py","ticketing/style.css"]
---

# 展演廳售票

模式：Operate。買家在通勤時用手機比較票區，入場前再找電子票。客服與營運從同一筆訂單、候補或名額紀錄核對結果。

## Direction contract

**THESIS:** 首頁是一張可直接選票的節目摺頁。用同列可比較的真實價格和張數取代佔滿手機的招貼。

**OWN-WORLD:** 松綠油墨、淺綠對頁和暖白紙面。白字日期印記識別場次；分欄、對齊的數字與節制的色標識別資料，限時待辦另外寫明期限與行動。

**STORY:** 買家比較含費價格與公開餘額、選區與張數、成立訂單，再回個人頁處理限時待辦。付款成功才能開啟電子票。客服先查紀錄，營運先看名額。

**FIRST VIEWPORT:** 頂列是展演廳售票與演練身分，下方是角色導覽。綠色場次帶內，左側月／日對齊右側場名與入場時間。兩區在淺綠對頁並排，票價與可購量有固定位置，底下緊接選票欄位；訪客在同一位置切換買家身分。窄螢幕維持兩區的比較關係。

**FORM:** 藝文節目摺頁，原七案第 1 案；指定第 5 案後由使用者改選。seed:9c5228fc464e3b25。依 `program.html` 的手機草圖實作。

**FINISH:** unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
