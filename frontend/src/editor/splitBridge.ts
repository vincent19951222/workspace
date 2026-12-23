import type { Editor } from "@tiptap/core";
import { closeHistory } from "@tiptap/pm/history";
import { Fragment, Schema, type Node as PMNode } from "@tiptap/pm/model";
import { TextSelection } from "@tiptap/pm/state";
import { Step } from "@tiptap/pm/transform";

export type EnBlockKind = "bilingualPair" | "bilingualHeading";

export interface EnBlockLocation {
  topIndex: number;
  topPos: number;
  topNode: PMNode;
  enNode: PMNode;
  enPos: number;
  enContentStart: number;
  enContentEnd: number;
}

/** 按稳定 ID（pairId / id）在最新主文档中解析对应英文子节点位置。 */
export function findEnBlockLocation(
  doc: PMNode,
  blockId: string,
  expectedType: EnBlockKind,
): EnBlockLocation | null {
  let offset = 0;
  for (let i = 0; i < doc.childCount; i += 1) {
    const node = doc.child(i);
    if (node.type.name === expectedType && node.childCount >= 2) {
      const id =
        expectedType === "bilingualPair" ? String(node.attrs.pairId || "") : String(node.attrs.id || "");
      if (id === blockId) {
        const zhNode = node.child(0);
        const enNode = node.child(1);
        const enPos = offset + 1 + zhNode.nodeSize;
        return {
          topIndex: i,
          topPos: offset,
          topNode: node,
          enNode,
          enPos,
          enContentStart: enPos + 1,
          enContentEnd: enPos + enNode.nodeSize - 1,
        };
      }
    }
    offset += node.nodeSize;
  }
  return null;
}

/** 构造仅包含单个英文子节点（enParagraph 或 enHeading）及主文档全部行内节点与 marks 的子 Schema。 */
export function createSingleEnBlockSchema(mainSchema: Schema, childNodeName: "enParagraph" | "enHeading"): Schema {
  const nodes: Record<string, unknown> = {
    doc: { content: childNodeName },
  };
  mainSchema.spec.nodes.forEach((name, spec) => {
    if (name === childNodeName || name === "text" || name === "hardBreak") {
      nodes[name] = spec;
    }
  });
  const marks: Record<string, unknown> = {};
  mainSchema.spec.marks.forEach((name, spec) => {
    marks[name] = spec;
  });
  return new Schema({
    nodes: nodes as ConstructorParameters<typeof Schema>[0]["nodes"],
    marks: marks as ConstructorParameters<typeof Schema>[0]["marks"],
  });
}

/** 将主文档中某个英文子节点的 Fragment 安全转换为子 Schema 的单块文档。 */
export function buildSubDocFromMainEnNode(subSchema: Schema, enNode: PMNode): PMNode {
  const childName = enNode.type.name as "enParagraph" | "enHeading";
  const childType = subSchema.nodes[childName];
  const json = enNode.toJSON();
  const childNode = childType ? subSchema.nodeFromJSON(json) : subSchema.nodes[childName].create();
  return subSchema.nodes.doc.create(null, childNode);
}

/** 将子视图的 content Fragment 转为可与主文档 enNode.content 比较的 JSON 串。 */
export function fragmentSignature(frag: Fragment): string {
  return JSON.stringify(frag.toJSON() ?? []);
}

export interface BridgeApplyResult {
  ok: boolean;
  reason?: "not_found" | "diverged" | "step_out_of_bounds" | "step_failed";
}

/**
 * 将单块英文子视图产生的局部 steps 安全映射到最新主文档的目标英文子节点内：
 * - 按稳定 ID 实时查找，核对节点类型和旧 Fragment 一致性；
 * - 所有 steps 严格限制在目标英文子节点内部 [enContentStart, enContentEnd]；
 * - 使用 allowHiddenEnMutation 仅放行本次已校验事务，不聚焦主编辑器、不触发主视图滚跳。
 */
export function applyEnSubStepsToMainEditor(
  mainEditor: Editor,
  params: {
    blockId: string;
    blockType: EnBlockKind;
    expectedOldEnContentJson: string;
    subSteps: readonly Step[];
    newEnHasText: boolean;
  },
): BridgeApplyResult {
  const { state, view } = mainEditor;
  const loc = findEnBlockLocation(state.doc, params.blockId, params.blockType);
  if (!loc) {
    return { ok: false, reason: "not_found" };
  }
  if (fragmentSignature(loc.enNode.content) !== params.expectedOldEnContentJson) {
    return { ok: false, reason: "diverged" };
  }

  const mainSchema = state.schema;
  const delta = loc.enPos; // subDoc 内子块内容起点为 1，主文档内为 enPos + 1
  const tr = state.tr;
  let runningEnEnd = loc.enContentEnd;

  for (const subStep of params.subSteps) {
    const raw = subStep.toJSON() as Record<string, unknown>;
    const rawFrom = typeof raw.from === "number" ? raw.from : -1;
    const rawTo = typeof raw.to === "number" ? raw.to : -1;
    if (rawFrom < 1 || rawTo < rawFrom) {
      return { ok: false, reason: "step_out_of_bounds" };
    }
    const mappedFrom = rawFrom + delta;
    const mappedTo = rawTo + delta;
    if (mappedFrom < loc.enContentStart || mappedTo > runningEnEnd) {
      return { ok: false, reason: "step_out_of_bounds" };
    }
    const shifted: Record<string, unknown> = {
      ...raw,
      from: mappedFrom,
      to: mappedTo,
    };
    if (typeof raw.gapFrom === "number") shifted.gapFrom = raw.gapFrom + delta;
    if (typeof raw.gapTo === "number") shifted.gapTo = raw.gapTo + delta;

    let mainStep: Step;
    try {
      mainStep = Step.fromJSON(mainSchema, shifted);
    } catch {
      return { ok: false, reason: "step_failed" };
    }
    const res = tr.maybeStep(mainStep);
    if (res.failed) {
      return { ok: false, reason: "step_failed" };
    }
    runningEnEnd = mainStep.getMap().map(runningEnEnd, 1);
  }

  if (!tr.docChanged) {
    return { ok: true };
  }

  // 同步更新父节点的 enReady 与 userEdited 属性（在同一事务内，保持一次 Undo 原子回退）
  const nextTopNode = tr.doc.nodeAt(loc.topPos);
  if (nextTopNode && nextTopNode.type.name === params.blockType) {
    if (nextTopNode.attrs.enReady !== params.newEnHasText || !nextTopNode.attrs.userEdited) {
      tr.setNodeMarkup(loc.topPos, undefined, {
        ...nextTopNode.attrs,
        enReady: params.newEnHasText,
        userEdited: true,
      });
    }
  }

  tr.setMeta("allowHiddenEnMutation", true);
  tr.setMeta("splitEnBridge", { blockId: params.blockId, blockType: params.blockType });
  view.dispatch(tr);
  return { ok: true };
}

/**
 * 按稳定 ID 在主文档内局部更新节点 attrs（用于表格/列表译文确认及原图策略同步，避免整篇 setContent 重置）。
 */
export function updateBlockAttrsInMainEditor(
  mainEditor: Editor,
  params: {
    nodeId: string;
    nodeTypes: readonly string[];
    attrsPatch: Record<string, unknown>;
    deleteAttrs?: readonly string[];
    addToHistory?: boolean;
    metaTag?: string;
  },
): boolean {
  const { state, view } = mainEditor;
  let targetPos = -1;
  let targetNode: PMNode | null = null;
  let offset = 0;
  for (let i = 0; i < state.doc.childCount; i += 1) {
    const child = state.doc.child(i);
    if (params.nodeTypes.includes(child.type.name) && String(child.attrs.id || "") === params.nodeId) {
      targetPos = offset;
      targetNode = child;
      break;
    }
    offset += child.nodeSize;
  }
  if (targetPos < 0 || !targetNode) return false;
  const nextAttrs: Record<string, unknown> = {
    ...(targetNode.attrs as Record<string, unknown>),
    ...params.attrsPatch,
  };
  for (const k of params.deleteAttrs || []) {
    delete nextAttrs[k];
  }
  const tr = state.tr
    .setNodeMarkup(targetPos, undefined, nextAttrs)
    .setMeta("allowHiddenEnMutation", true);
  if (params.addToHistory === false) {
    tr.setMeta("addToHistory", false);
  }
  if (params.metaTag) {
    tr.setMeta(params.metaTag, true);
  }
  view.dispatch(tr);
  return true;
}

/**
 * 服务器结构同步/转图/恢复原文/409 合并回写主文档：
 * - 替换前后均执行 closeHistory，并携带 addToHistory: false、preventUpdate: true、allowHiddenEnMutation: true；
 * - 确保 Ctrl/Cmd+Z 绝不能撤销服务器结构提交或复活已失效的 figureGroupSlot。
 */
export function replaceMainDocWithoutHistory(
  mainEditor: Editor,
  nextDocJson: Record<string, unknown>,
): boolean {
  if (mainEditor.isDestroyed) return false;
  const { state, view } = mainEditor;
  let nextDoc: PMNode;
  try {
    nextDoc = state.schema.nodeFromJSON(nextDocJson);
  } catch {
    return false;
  }

  // 替换前先切分当前历史组
  const preTr = closeHistory(state.tr).setMeta("addToHistory", false).setMeta("preventUpdate", true);
  view.dispatch(preTr);

  const curState = view.state;
  const replaceTr = closeHistory(curState.tr)
    .replaceWith(0, curState.doc.content.size, nextDoc.content)
    .setMeta("addToHistory", false)
    .setMeta("preventUpdate", true)
    .setMeta("allowHiddenEnMutation", true);

  const clampedPos = Math.min(curState.selection.from, Math.max(0, replaceTr.doc.content.size));
  try {
    replaceTr.setSelection(TextSelection.near(replaceTr.doc.resolve(clampedPos)));
  } catch {
    // 忽略特殊边界选区，保留 ProseMirror 默认就近选区
  }
  view.dispatch(replaceTr);

  // 替换后再切分一次历史组，防止后续编辑与前序历史黏连
  const postTr = closeHistory(view.state.tr).setMeta("addToHistory", false).setMeta("preventUpdate", true);
  view.dispatch(postTr);
  return true;
}

// ---------------------------------------------------------------------------
// 409 三方合并（基线 / 本地 / 远端，按稳定 ID 分开合并标题、zh/en 子节点与属性）
// ---------------------------------------------------------------------------

export interface ArticleSnapshotForMerge {
  title: string;
  titleEn: string;
  author: string;
  document: Record<string, unknown>;
}

export interface ThreeWayMergeResult {
  ok: boolean;
  reason?: string;
  merged?: ArticleSnapshotForMerge;
  remoteChangedDoc?: boolean;
}

function stableNodeKey(node: Record<string, unknown>): string {
  const a = (node.attrs || {}) as Record<string, unknown>;
  const id = String(a.pairId || a.id || a.groupId || "");
  return id ? `${String(node.type || "")}:${id}` : "";
}

function eqJson(a: unknown, b: unknown): boolean {
  return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
}

function mergeScalar3<T>(base: T, local: T, remote: T): { ok: true; value: T; tookRemote: boolean } | { ok: false } {
  const localChanged = !eqJson(local, base);
  const remoteChanged = !eqJson(remote, base);
  if (!localChanged) return { ok: true, value: remote, tookRemote: remoteChanged };
  if (!remoteChanged) return { ok: true, value: local, tookRemote: false };
  if (eqJson(local, remote)) return { ok: true, value: local, tookRemote: false };
  return { ok: false };
}

function cloneJson<T>(v: T): T {
  return JSON.parse(JSON.stringify(v)) as T;
}

function mergeSingleNode3(
  baseNode: Record<string, unknown>,
  localNode: Record<string, unknown>,
  remoteNode: Record<string, unknown>,
): { ok: true; node: Record<string, unknown>; tookRemote: boolean } | { ok: false; reason: string } {
  if (localNode.type !== baseNode.type || remoteNode.type !== baseNode.type) {
    return { ok: false, reason: "节点类型分歧" };
  }
  const ntype = String(baseNode.type || "");
  if (eqJson(localNode, baseNode)) {
    return { ok: true, node: cloneJson(remoteNode), tookRemote: !eqJson(remoteNode, baseNode) };
  }
  if (eqJson(remoteNode, baseNode)) {
    return { ok: true, node: cloneJson(localNode), tookRemote: false };
  }
  if (eqJson(localNode, remoteNode)) {
    return { ok: true, node: cloneJson(localNode), tookRemote: false };
  }

  const baseAttrs = (baseNode.attrs || {}) as Record<string, unknown>;
  const localAttrs = (localNode.attrs || {}) as Record<string, unknown>;
  const remoteAttrs = (remoteNode.attrs || {}) as Record<string, unknown>;

  if (ntype === "bilingualPair" || ntype === "bilingualHeading") {
    const bCh = (baseNode.content as Record<string, unknown>[]) || [];
    const lCh = (localNode.content as Record<string, unknown>[]) || [];
    const rCh = (remoteNode.content as Record<string, unknown>[]) || [];
    if (bCh.length < 2 || lCh.length < 2 || rCh.length < 2) {
      return { ok: false, reason: "双语节点结构异常" };
    }
    const zhM = mergeScalar3(bCh[0], lCh[0], rCh[0]);
    const enM = mergeScalar3(bCh[1], lCh[1], rCh[1]);
    if (!zhM.ok || !enM.ok) {
      return { ok: false, reason: "同一语种段落同时被修改" };
    }
    const mergedAttrs: Record<string, unknown> = {};
    const keys = new Set([...Object.keys(baseAttrs), ...Object.keys(localAttrs), ...Object.keys(remoteAttrs)]);
    let tookRemote = zhM.tookRemote || enM.tookRemote;
    for (const k of keys) {
      if (k === "enReady" || k === "userEdited") continue;
      const m = mergeScalar3(baseAttrs[k], localAttrs[k], remoteAttrs[k]);
      if (!m.ok) return { ok: false, reason: `节点属性 ${k} 存在双端冲突` };
      if (m.value !== undefined) mergedAttrs[k] = cloneJson(m.value);
      if (m.tookRemote) tookRemote = true;
    }
    mergedAttrs.userEdited = Boolean(localAttrs.userEdited || remoteAttrs.userEdited);
    return {
      ok: true,
      node: {
        type: ntype,
        attrs: mergedAttrs,
        content: [cloneJson(zhM.value), cloneJson(enM.value)],
      },
      tookRemote,
    };
  }

  if (ntype === "protectedTable") {
    const srcFields = ["headers", "rows", "alignments"] as const;
    const enFields = ["headersEn", "rowsEn", "enSourceHash", "enNeedsReview"] as const;
    const localSrcChanged = srcFields.some((f) => !eqJson(localAttrs[f], baseAttrs[f]));
    const remoteSrcChanged = srcFields.some((f) => !eqJson(remoteAttrs[f], baseAttrs[f]));
    const localEnChanged = enFields.some((f) => !eqJson(localAttrs[f], baseAttrs[f]));
    const remoteEnChanged = enFields.some((f) => !eqJson(remoteAttrs[f], baseAttrs[f]));
    if ((localSrcChanged && remoteEnChanged) || (remoteSrcChanged && localEnChanged)) {
      return { ok: false, reason: "表格源内容与英文译文存在源指纹冲突" };
    }
    const mergedAttrs = cloneJson(baseAttrs);
    let tookRemote = false;
    for (const f of [...srcFields, ...enFields]) {
      const m = mergeScalar3(baseAttrs[f], localAttrs[f], remoteAttrs[f]);
      if (!m.ok) return { ok: false, reason: `表格字段 ${f} 存在冲突` };
      if (m.value !== undefined) mergedAttrs[f] = cloneJson(m.value);
      if (m.tookRemote) tookRemote = true;
    }
    return { ok: true, node: { type: ntype, attrs: mergedAttrs }, tookRemote };
  }

  if (ntype === "bulletList" || ntype === "orderedList") {
    const localSrcChanged = !eqJson(localNode.content, baseNode.content) || !eqJson(localAttrs.start, baseAttrs.start);
    const remoteSrcChanged = !eqJson(remoteNode.content, baseNode.content) || !eqJson(remoteAttrs.start, baseAttrs.start);
    const enFields = ["enItems", "enSourceHash", "enNeedsReview"] as const;
    const localEnChanged = enFields.some((f) => !eqJson(localAttrs[f], baseAttrs[f]));
    const remoteEnChanged = enFields.some((f) => !eqJson(remoteAttrs[f], baseAttrs[f]));
    if ((localSrcChanged && remoteEnChanged) || (remoteSrcChanged && localEnChanged)) {
      return { ok: false, reason: "列表源内容与英文译文存在源指纹冲突" };
    }
    const contentM = mergeScalar3(baseNode.content, localNode.content, remoteNode.content);
    const startM = mergeScalar3(baseAttrs.start, localAttrs.start, remoteAttrs.start);
    if (!contentM.ok || !startM.ok) {
      return { ok: false, reason: "列表正文存在双端冲突" };
    }
    const mergedAttrs = cloneJson(baseAttrs);
    if (startM.value !== undefined) mergedAttrs.start = startM.value;
    let tookRemote = contentM.tookRemote || startM.tookRemote;
    for (const f of enFields) {
      const m = mergeScalar3(baseAttrs[f], localAttrs[f], remoteAttrs[f]);
      if (!m.ok) return { ok: false, reason: `列表英文字段 ${f} 存在冲突` };
      if (m.value !== undefined) mergedAttrs[f] = cloneJson(m.value);
      if (m.tookRemote) tookRemote = true;
    }
    return {
      ok: true,
      node: { type: ntype, attrs: mergedAttrs, content: cloneJson(contentM.value) },
      tookRemote,
    };
  }

  if (ntype === "originalImage") {
    const zhFields = ["src", "alt", "captionZh", "assetId", "missing", "sourceAssetId", "sourceSha256"] as const;
    const enFields = ["enPolicy", "enAssetId", "enSteps", "captionEn", "sourceLanguage"] as const;
    const localZhChanged = zhFields.some((f) => !eqJson(localAttrs[f], baseAttrs[f]));
    const remoteZhChanged = zhFields.some((f) => !eqJson(remoteAttrs[f], baseAttrs[f]));
    const localEnChanged = enFields.some((f) => !eqJson(localAttrs[f], baseAttrs[f]));
    const remoteEnChanged = enFields.some((f) => !eqJson(remoteAttrs[f], baseAttrs[f]));
    if ((localZhChanged && remoteEnChanged) || (remoteZhChanged && localEnChanged)) {
      return { ok: false, reason: "原图源资产与英文处置策略存在冲突" };
    }
    const mergedAttrs = cloneJson(baseAttrs);
    let tookRemote = false;
    for (const f of [...zhFields, ...enFields]) {
      const m = mergeScalar3(baseAttrs[f], localAttrs[f], remoteAttrs[f]);
      if (!m.ok) return { ok: false, reason: `原图字段 ${f} 存在冲突` };
      if (m.value !== undefined) mergedAttrs[f] = cloneJson(m.value);
      if (m.tookRemote) tookRemote = true;
    }
    return { ok: true, node: { type: ntype, attrs: mergedAttrs }, tookRemote };
  }

  return { ok: false, reason: `块 ${ntype} 存在双端冲突` };
}

export function threeWayMergeArticle(
  base: ArticleSnapshotForMerge,
  local: ArticleSnapshotForMerge,
  remote: ArticleSnapshotForMerge,
): ThreeWayMergeResult {
  const titleM = mergeScalar3(base.title, local.title, remote.title);
  const titleEnM = mergeScalar3(base.titleEn, local.titleEn, remote.titleEn);
  const authorM = mergeScalar3(base.author, local.author, remote.author);
  if (!titleM.ok || !titleEnM.ok || !authorM.ok) {
    return { ok: false, reason: "标题或作者存在双端并发修改，请核对后刷新。" };
  }

  const baseNodes = ((base.document.content as Record<string, unknown>[]) || []);
  const localNodes = ((local.document.content as Record<string, unknown>[]) || []);
  const remoteNodes = ((remote.document.content as Record<string, unknown>[]) || []);

  const baseKeys = baseNodes.map(stableNodeKey);
  const localKeys = localNodes.map(stableNodeKey);
  const remoteKeys = remoteNodes.map(stableNodeKey);

  if (baseKeys.some((k) => !k) || localKeys.some((k) => !k) || remoteKeys.some((k) => !k)) {
    // 含无稳定 ID 的节点（如 horizontalRule）时，仅在结构顺序完全一致时合并
    if (localNodes.length !== baseNodes.length || remoteNodes.length !== baseNodes.length) {
      return { ok: false, reason: "文档结构已变更，请核对并刷新最新版本。" };
    }
    const mergedContent: Record<string, unknown>[] = [];
    let remoteChangedDoc = false;
    for (let i = 0; i < baseNodes.length; i += 1) {
      const m = mergeSingleNode3(baseNodes[i], localNodes[i], remoteNodes[i]);
      if (!m.ok) return { ok: false, reason: m.reason };
      mergedContent.push(m.node);
      if (m.tookRemote) remoteChangedDoc = true;
    }
    return {
      ok: true,
      merged: {
        title: titleM.value,
        titleEn: titleEnM.value,
        author: authorM.value,
        document: { ...cloneJson(remote.document), type: "doc", content: mergedContent },
      },
      remoteChangedDoc,
    };
  }

  const baseMap = new Map(baseNodes.map((n, i) => [baseKeys[i], n]));
  const localMap = new Map(localNodes.map((n, i) => [localKeys[i], n]));
  const remoteMap = new Map(remoteNodes.map((n, i) => [remoteKeys[i], n]));

  const localStructChanged = !eqJson(localKeys, baseKeys);
  const remoteStructChanged = !eqJson(remoteKeys, baseKeys);

  if (localStructChanged && remoteStructChanged && !eqJson(localKeys, remoteKeys)) {
    return { ok: false, reason: "文档结构存在双端分歧（如同时增删或转图），请保留本地内容后手动核对。" };
  }

  const targetKeys = remoteStructChanged ? remoteKeys : localKeys;
  const targetMap = remoteStructChanged ? remoteMap : localMap;

  // 若远端移除/替换了本地修改过的节点，或本地移除了远端修改过的节点，一律视为冲突
  for (const [k, bn] of baseMap.entries()) {
    const ln = localMap.get(k);
    const rn = remoteMap.get(k);
    if (!rn && ln && !eqJson(ln, bn)) {
      return { ok: false, reason: "你编辑的段落已在服务端被转图或移除，请核对最新稿件。" };
    }
    if (!ln && rn && !eqJson(rn, bn)) {
      return { ok: false, reason: "你删除的段落在服务端已有更新，请核对最新稿件。" };
    }
  }

  const mergedContent: Record<string, unknown>[] = [];
  let remoteChangedDoc = remoteStructChanged;
  for (const k of targetKeys) {
    const bn = baseMap.get(k);
    const ln = localMap.get(k);
    const rn = remoteMap.get(k);
    if (bn && ln && rn) {
      const m = mergeSingleNode3(bn, ln, rn);
      if (!m.ok) return { ok: false, reason: m.reason };
      mergedContent.push(m.node);
      if (m.tookRemote) remoteChangedDoc = true;
    } else {
      const picked = targetMap.get(k);
      if (!picked) return { ok: false, reason: "节点映射缺失" };
      mergedContent.push(cloneJson(picked));
    }
  }

  return {
    ok: true,
    merged: {
      title: titleM.value,
      titleEn: titleEnM.value,
      author: authorM.value,
      document: { ...cloneJson(remote.document), type: "doc", content: mergedContent },
    },
    remoteChangedDoc,
  };
}
