# 1 分钟看懂带竖线 | 的 HL7 日志 · Read HL7 Logs in 1 Min

医院联调群里甩来一截带竖线 `|` 的日志，新人扫一眼往往发懵。其实它就是一张==没画边框的纯文本表格==。

Dropped a raw pipe-filled log into a hospital integration chat? Don't panic. Underneath the symbols, it's just a ==plain-text table without borders==.

```hl7
MSH|^~\&|LIS|HOSP|HIS|HOSP|20261201091500||ORU^R01|MSG001|P|2.4
PID|1||P10086||张伟||19880512|M
OBX|1|NM|GLU^空腹血糖||5.6|mmol/L|3.9-6.1|N|||F
```

## 认清三层符号，一眼分清谁管什么 // Three Delimiters, One Simple Grid

读懂一条 HL7 v2 报文，从大到小记住 **回车分段、竖线切格、尖号拆小格** 就够了，联调最常盯的就是 `MSH`、`PID`、`OBX` 这三行。

To read any HL7 v2 message, remember three levels top-down: **line breaks split segments, pipes `|` split fields, and carets `^` split sub-fields**. Most troubleshooting comes down to `MSH`, `PID`, and `OBX`.

![HL7 三层切分与核心三行总览 // HL7 3-Level Delimiters & Top 3 Segments](./images/hl7-card-01-overview.png)

## 拆开 `PID` 和 `OBX`，记住空位照样占位 // Dissecting `PID` & `OBX`: Empty Slots Still Count

顺着竖线往右数，碰到 `||` 紧挨着表示这格留空，++空着也占编号，漏数一个后面全错位++。格子里再用 `^` 拆出代码和名称，就能直接读出实测值与终稿状态 `F`。

Count fields left to right after each `|`. Two pipes together (`||`) mark an empty field, ++and empty slots still count—skip one and every field shifts++. Inside a field, `^` separates sub-values so you can read the test code, value, and Final (`F`) status straight off the line.

![PID 空位占位与 OBX 数值拆解 // PID Empty-Slot Grid & OBX Value Breakdown](./images/hl7-card-02-pid-obx.png)

## 唯一容易数错的坑，在第一行 `MSH` // The One Trap: Counting `MSH-1`

业务行都按「见竖线加一」数，唯独第一行 `MSH` 例外。++紧跟在 `MSH` 后面的第一个竖线 `|` 自己就算 `MSH-1`++，真正的数据从第 3 格才开始。

Regular segments start Field 1 after the first pipe, except `MSH`. ++The very first `|` right after `MSH` counts as `MSH-1` itself++, so real payload data starts at `MSH-3`.

![MSH-1 常见错法与正确数法对比 // MSH-1 Off-by-One Trap: Wrong vs Right](./images/hl7-card-03-msh-trap.png)

## 联调群拿到日志，三步拍板 // 3-Step Triage in Any Integration Chat

下次群里再飘来一屏带竖线的报文，按顺序盯住 `MSH-9`、`PID-3`、`OBX-5/11`，**发错人还是漏传值，1 分钟就能拍板**。

Next time a wall of pipes drops in chat, verify `MSH-9`, `PID-3`, and `OBX-5/11` in order. **Wrong patient or missing result—you can call it in 1 minute.**

![1 分钟 HL7 双语联调速查卡 // 1-Minute Bilingual HL7 Triage Checklist](./images/hl7-card-04-checklist.png)

> 转发或收藏最后这张速查卡，下回联调不再干等研发翻译日志。
>
> Save or share the cheat sheet above so nobody gets stuck translating raw HL7 logs next time.
