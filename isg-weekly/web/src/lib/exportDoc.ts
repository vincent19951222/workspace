/*
 * WORD 导出：一期 public/app.js exportWord 的模板逻辑平移
 * 内容口径不变：标题线红色 #E60012、编号按当前汇报顺序、可选字段不占位
 */
import type { Category, Item, Member, Week } from "@/types"
import { esc, fmtBeijing } from "@/lib/format"

export function exportWord(m: Member, week: Week, cats: Category[]): void {
  const wt = (s: unknown) => esc(s).replace(/\n/g, "<br>")
  const catById = (id: number): Category =>
    cats.find((c) => c.id === id) || { id: 0, name: "未分类", color: "#9DA1A8" }
  const cnt = (st: string) => m.items.filter((i) => i.status === st).length

  let h = `<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word">
<head><meta charset="utf-8"><style>
body{font-family:"微软雅黑","Microsoft YaHei";font-size:11pt;line-height:1.7;color:#1A1A1A;}
h1{font-size:17pt;color:#17181A;border-bottom:2.5px solid #E60012;padding-bottom:8pt;margin-bottom:4pt;}
.sub{font-size:10pt;color:#777;margin-bottom:18pt;}
h2{font-size:13pt;color:#B70011;margin:20pt 0 8pt;border-bottom:1px solid #DDD;padding-bottom:4pt;}
h3{font-size:11.5pt;margin:14pt 0 4pt;}
p{margin:3pt 0;}
.lab{color:#888;font-size:9.5pt;}
.meta{color:#999;font-size:9.5pt;}
</style></head><body>`
  h += `<h1>信息系统组工作小结</h1><div class="sub">${esc(m.name)} · ${esc(week.label)} 周 · 共 ${m.items.length} 项（进行中 ${cnt("进行中")} / 已完成 ${cnt("已完成")} / 停滞 ${cnt("停滞")}）</div>`
  h += `<h2>本周总述</h2><p>${m.summary ? wt(m.summary) : "无"}</p>`
  h += `<h2>本周工作事项</h2>`
  if (!m.items.length) h += `<p>（本周尚无汇报事项）</p>`
  m.items.forEach((it: Item, i: number) => {
    const pct = it.progress !== null ? ` · ${it.progress}%` : ""
    h += `<h3>${i + 1}、【${esc(catById(it.cat_id).name)}】${wt(it.title)}　<span class="meta">[${esc(it.status)}${pct}]</span></h3>`
    h += `<p><span class="lab">本周工作内容和进展：</span><br>${wt(it.done)}</p>`
    if (it.block) h += `<p><span class="lab">卡点和风险：</span><br>${wt(it.block)}</p>`
    if (it.next) h += `<p><span class="lab">下周工作计划：</span><br>${wt(it.next)}</p>`
    if (it.updated_at) h += `<p class="meta">最近更新：${esc(fmtBeijing(it.updated_at))}（北京时间）</p>`
  })
  h += `</body></html>`
  const blob = new Blob(["\ufeff" + h], { type: "application/msword;charset=utf-8" })
  const a = document.createElement("a")
  a.href = URL.createObjectURL(blob)
  a.download = `信息系统组工作小结-${m.name}-${week.label}周.doc`
  document.body.appendChild(a)
  a.click()
  a.remove()
}
