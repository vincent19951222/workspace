/** 展示顺序：其他成员保持接口顺序，李晓风放在最后；不修改原数组。 */
export function orderMembers<T extends { name: string }>(members: readonly T[]): T[] {
  return [...members].sort((a, b) => Number(a.name === "李晓风") - Number(b.name === "李晓风"))
}
