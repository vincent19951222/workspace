/* API 数据结构（以 src/api.js 实际响应为准） */

export interface Me {
  id: number
  name: string
  mustChange: boolean
  canManageMembers: boolean
}

export interface User {
  id: number
  name: string
}

export interface Category {
  id: number
  name: string
  color: string
}

export interface Week {
  id: number
  label: string
  date_anchor: string
}

export interface Item {
  id: number
  task_id: number | null
  user_id: number
  cat_id: number
  title: string
  status: string
  progress: number | null
  done: string
  block: string
  next: string
  sort_order: number
  updated_at: string | null
}

export interface Continuation {
  task_id: number
  source_week: Week
  source_item: Item
  current_item_id: number | null
}

export interface ContinuationDraft {
  source: Item
  week: Week
  sourceLabel: string
}

export interface Member {
  id: number
  name: string
  filled: boolean
  count: number
  summary: string
  summary_updated_at: string | null
  items: Item[]
  drafts?: Item[]
}

export interface AttentionItem {
  id: number
  user_id: number
  user_name: string
  cat_id: number
  cat_name: string
  title: string
  status: string
  block: string
}

export interface BoardStats {
  totalMembers: number
  filledMembers: number
  itemCount: number
  statusCounts: Record<string, number>
  blockedCount: number
  byCategory: { id: number; name: string; color: string; count: number }[]
  attention: AttentionItem[]
}

export interface Board {
  week: { id: number; label: string; date_anchor: string }
  cats: Category[]
  stats: BoardStats
  members: Member[]
}

export type View = 'all' | number

export const STATUS_OPTS = ['进行中', '已完成', '停滞'] as const
export type Status = (typeof STATUS_OPTS)[number]
