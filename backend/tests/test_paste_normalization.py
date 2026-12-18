"""回归测试：纯文本粘连粘贴纠偏（TSV 表格、粘连编号章节与粘连单行 SQL）。"""

from __future__ import annotations

from app.importers.parser import parse_markdown_text


COLLEAGUE_GLUED_SAMPLE = """第一期｜微信有几万条聊天记录，为什么一搜就能找到？

今天，我们就从这个熟悉的场景出发，认识一下 IT 世界里一位重要的幕后工作者——数据库。01｜如果没有数据库，会发生什么？想象一下，你入职了一家公司，领导交给你一项任务。

于是，数据库就派上了用场。02｜数据库到底长什么样？对于没有接触过数据库的朋友来说，可以先从最熟悉的 Excel 开始理解。

假设我们建立了一张医院项目表。项目编号\t医院名称\t所在城市\t项目状态001\t第一医院\t南京\t已验收002\t中心医院\t苏州\t实施中003\t人民医院\t南京\t实施中004\t第二医院\t无锡\t已验收005\t中医院\t南京\t实施中

它们可以帮助我们完成数据的存储、查询、修改、权限管理等工作。03｜其实，你每天都在使用数据库可能有同事会说：

如果换成 SQL，就可以这样写。SELECT *FROM 项目表WHERE 所在城市 = '南京';看起来有点陌生？

最终，我们就能得到下面的结果。项目编号\t医院名称\t所在城市\t项目状态001\t第一医院\t南京\t已验收003\t人民医院\t南京\t实施中005\t中医院\t南京\t实施中

只需要再增加一个条件。SELECT *FROM 项目表WHERE 所在城市 = '南京'AND 项目状态 = '实施中';这里的 AND，就是“并且”的意思。

假设你有三条聊天记录。编号\t聊天内容001\t明天去南京出差002\t南京项目已经验收003\t今天完成苏州项目的培训

假设某套信息系统每分钟保存一次相关数据。采集时间\t床号\t心率\t血氧饱和度08:00\t01床\t78\t98%08:01\t01床\t80\t98%08:02\t01床\t82\t99%08:03\t01床\t79\t98%

以上数据仅用于原理演示。
"""


def test_colleague_glued_paste_recovers_headings_tables_and_sql() -> None:
    imp = parse_markdown_text(COLLEAGUE_GLUED_SAMPLE)
    nodes = imp.document["content"]

    headings = [
        "".join(t.get("text", "") for t in n["content"][0]["content"])
        for n in nodes
        if n["type"] == "bilingualHeading"
    ]
    assert "01｜如果没有数据库，会发生什么？" in headings
    assert "02｜数据库到底长什么样？" in headings

    tables = [n for n in nodes if n["type"] == "protectedTable"]
    assert len(tables) == 4
    # 医院项目表（5 行数据）
    assert tables[0]["attrs"]["headers"] == ["项目编号", "医院名称", "所在城市", "项目状态"]
    assert len(tables[0]["attrs"]["rows"]) == 5
    assert tables[0]["attrs"]["rows"][0] == ["001", "第一医院", "南京", "已验收"]
    assert tables[0]["attrs"]["rows"][4] == ["005", "中医院", "南京", "实施中"]
    # 筛选结果表（3 行数据，非连续编号 001/003/005 依然严格递增）
    assert len(tables[1]["attrs"]["rows"]) == 3
    # 聊天记录表（2 列 3 行）
    assert tables[2]["attrs"]["headers"] == ["编号", "聊天内容"]
    assert len(tables[2]["attrs"]["rows"]) == 3
    # 生命体征表（按 HH:MM 时间戳边界拆出 4 行）
    assert tables[3]["attrs"]["headers"] == ["采集时间", "床号", "心率", "血氧饱和度"]
    assert len(tables[3]["attrs"]["rows"]) == 4
    assert tables[3]["attrs"]["rows"][0] == ["08:00", "01床", "78", "98%"]

    code_blocks = [n for n in nodes if n["type"] == "protectedCodeBlock"]
    assert len(code_blocks) == 2
    assert code_blocks[0]["attrs"]["language"] == "sql"
    sql1 = code_blocks[0]["content"][0]["text"]
    assert "SELECT *" in sql1
    assert "FROM 项目表" in sql1
    assert "WHERE 所在城市 = '南京';" in sql1
    sql2 = code_blocks[1]["content"][0]["text"]
    assert "AND 项目状态 = '实施中';" in sql2

    # 确认没有标点的 `03｜其实，你每天都在使用数据库可能有同事会说：` 已与前段分离且未强行切坏中文字
    zh_paras = [
        "".join(t.get("text", "") for t in n["content"][0]["content"])
        for n in nodes
        if n["type"] == "bilingualPair"
    ]
    assert any(p.startswith("03｜其实，你每天都在使用数据库可能有同事会说：") for p in zh_paras)


def test_multiline_tsv_table_is_converted_to_protected_table() -> None:
    raw = """# Excel 表格粘贴测试

先看原始数据。

日常操作\t背后涉及的数据
打开微信\t联系人、聊天记录
点一份外卖\t商家、商品、配送地址
查询高铁票\t车次、座位、余票信息

看懂了吗？
"""
    imp = parse_markdown_text(raw)
    tables = [n for n in imp.document["content"] if n["type"] == "protectedTable"]
    assert len(tables) == 1
    assert tables[0]["attrs"]["headers"] == ["日常操作", "背后涉及的数据"]
    assert len(tables[0]["attrs"]["rows"]) == 3
    assert tables[0]["attrs"]["rows"][1] == ["点一份外卖", "商家、商品、配送地址"]


def test_fenced_code_and_standalone_clean_sql_are_not_mutated() -> None:
    raw = """# 正常 Markdown 保护测试

SELECT COUNT(*) AS total_orders FROM lis_lab_orders WHERE patient_id = 'P10086';

```txt
保持原样。01｜这里在代码块里不要拆？不应该变成标题。
项目编号\t医院名称001\t第一医院002\t中心医院
```
"""
    imp = parse_markdown_text(raw)
    nodes = imp.document["content"]
    # 干净独立 SQL 行未被擅自转为代码块（兼容 Phase 1 测试约束）
    assert not any(n["type"] == "protectedCodeBlock" and n["attrs"]["language"] == "sql" for n in nodes)
    # 围栏代码块内容完全原样保留
    txt_blocks = [n for n in nodes if n["type"] == "protectedCodeBlock" and n["attrs"]["language"] == "txt"]
    assert len(txt_blocks) == 1
    assert "01｜这里在代码块里不要拆？" in txt_blocks[0]["content"][0]["text"]
