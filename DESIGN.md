---
name: 展演廳售票
description: 以藝文節目摺頁的日期、分欄與色標整理購票及售後紀錄。
colors:
  ink: "#193e36"
  pine: "#204d45"
  pine-hover: "#143a33"
  paper: "#f9fbf5"
  leaf: "#e2efdf"
  line: "#b5c7b7"
  muted: "#4d6559"
  alert: "#993e21"
  focus: "#a23e1b"
typography:
  body:
    fontFamily: 'system-ui, "PingFang TC", "Microsoft JhengHei", sans-serif'
    fontSize: "1rem"
    lineHeight: 1.55
  heading:
    fontSize: "2rem"
    lineHeight: 1.25
  section:
    fontSize: "1.4rem"
    fontWeight: 740
    lineHeight: 1.25
  date:
    fontFamily: "Georgia, serif"
    fontWeight: 700
rounded:
  control: "3px"
spacing:
  gutter: "1.125rem"
  gutter-wide: "2rem"
  section: "1.5rem"
components:
  button-primary:
    backgroundColor: "{colors.pine}"
    textColor: "#ffffff"
    rounded: "{rounded.control}"
    padding: ".48rem 1rem"
  button-secondary:
    backgroundColor: "transparent"
    textColor: "{colors.pine}"
    rounded: "{rounded.control}"
  button-destructive:
    backgroundColor: "#ffffff"
    textColor: "{colors.alert}"
    rounded: "{rounded.control}"
  field:
    backgroundColor: "#ffffff"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    padding: ".48rem .65rem"
  navigation:
    textColor: "{colors.ink}"
  comparison:
    backgroundColor: "{colors.leaf}"
    textColor: "{colors.ink}"
---

# Design System: 展演廳售票

## Overview

**Creative North Star: "藝文節目摺頁"**

買家在手機上比較票區，客服和營運在桌前逐筆核對。兩種情境共用清楚的日期、靠齊的數字與留白；紙面上的虛線把可以對照的資料分開。

**Key Characteristics:**

- 松綠場次帶搭配月／日印記。
- 同類資料在同一欄，保留票價與張數的單位。
- 狀態旁寫出下一個能採取的動作。

## Colors

松綠用在場次帶、連結和主要按鈕。暖白是頁底，淺綠襯托票價、名額與票面資料。次要說明用灰綠；限時付款、售罄或取消等需要留意的狀態使用磚紅，並寫明原因。鍵盤焦點有自己的深橘色外框。

## Typography

中文介面使用系統字體；等寬數字讓金額、張數與臺灣時間容易對齊。場次印記的月、日才使用襯線數字。入場碼獨立成行，以等寬字顯示，長碼可折行、可整段選取。

## Layout

內容寬度上限為 `66rem`。手機保留兩個票區的並排關係，同區另批核定的價格向下排列。在 `48rem` 以上，選票表單移到比較區旁邊，個人頁、客服及營運的頁內目錄則移至左側。

## Elevation & Depth

主要內容以底色、實線和摺線區隔。只有展開的身分切換面板帶陰影，讓人看得出它覆在目前頁面上。

## Shapes

節目帶、票區及紀錄採直角。表單欄位和按鈕保留小圓角；原生選單、核取方塊和可展開的說明維持熟悉的操作方式。

## Components

- **導覽：** 實線底線標示目前頁面。鍵盤使用者可以從第一個連結直接跳至主要內容。
- **表單：** 標籤常駐在欄位上方，控制項至少高 `2.75rem`。主要提交用松綠實底；取消未付訂單或放棄獲配使用磚紅外框。
- **票區比較：** 依序列出票區、含費單價與公開可購張數。不同票區以直向摺線分隔，同票區的不同價格批次以橫線分隔。
- **限時待辦：** 依付款期限排序，列出狀態、票區、張數與原單或獲配入口。款項查核中時，只在原單顯示處理狀態。

## Do's and Don'ts

- 保留文字狀態，即使無法分辨色彩也能判斷下一步。
- 把候補、訂單和可入場的電子票清楚區分。
- 不用示意碼代替真正的入場憑證。
