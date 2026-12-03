import { api } from "./config";
import type { ListResponse } from "@/types";
import type { DialogueLine, StoryContent } from "./api-daily-story";
import { formatDailyStoryType } from "./api-daily-story";

export interface GoldChatListItem {
  id: number;
  source_id: string;
  url?: string;
  title: string;
  bili_title?: string;
  status: string;
  review_outcome?: { kind: string; label: string } | null;
  mechanism: string;
  structure_type: string;
  conflict_core?: string;
  auto_score?: number;
  has_gold_chat: boolean;
  gold_chat_stale?: boolean;
  chat_chars?: number;
  chat_lines?: number;
  scene_title?: string;
  exported_at?: string;
  structure_score?: number | null;
  humor_score?: number | null;
  gold_chat_daily_story_id?: number | null;
  gold_chat_error?: GoldChatErrorInfo | null;
  collect_error?: GoldStoryCollectionError | null;
  /** 远程/本机正在把这条金故事转成对话稿 */
  gold_chat_converting?: boolean;
  updated_at?: string;
}

export type GoldChatListResponse = ListResponse<GoldChatListItem>;

export interface GoldStoryDump {
  candidate_generation_state?: "current_attempt" | "previous_attempt" | "not_generated";
  story_raw?: string;
  perspective?: string;
  funny_why?: string;
  beat?: string[];
  banned_literals?: string[];
  dialogue_seed?: Array<{ speaker?: string; intent?: string }>;
  setting?: string;
  closing_intent?: string;
  speaker_map_note?: string;
  scene_contract?: Record<string, unknown>;
  source_type?: string;
  transcript_path?: string;
}

export interface GoldChatPayload {
  chat_chars?: number;
  chat_lines?: number;
  exported_at?: string;
  export_missing?: boolean;
  scene_title?: string;
  daily_story?: StoryContent;
  gold_meta?: Record<string, unknown>;
}

export interface GoldStoryAudit {
  content_review?: { assessment?: string; next_action?: string; source_usable?: string; final_group?: string; reviewed_at?: string };
  reason_category?: string;
  reason_label?: string;
  pass?: boolean;
  stage?: string;
  reject_reasons?: string[];
  audit_notes?: string;
  llm_scores?: {
    sibling_fit?: number;
    age_fit?: number;
    conflict_usable?: number;
    mapping_fit?: number;
  };
}

export interface GoldStoryCollectionError {
  error: string;
  stage?: string | null;
  attempts: number;
}

export function formatCollectionFailure(stage?: string | null): string {
  if (stage?.startsWith("H0b")) return "媒体处理失败";
  if (stage?.startsWith("H0c")) return "整理失败";
  if (stage === "LLM") return "内容分析失败";
  if (stage === "H1") return "筛选失败";
  return "处理失败";
}

export interface GoldChatErrorInfo {
  error: string;
  failed_at?: string;
  review_status?: "review_pending";
}

export interface GoldChatReviewPendingInfo {
  status: "review_pending";
  candidate: StoryContent;
  error?: string;
  failed_at?: string;
  stage?: string;
}

export interface GoldStoryDetail {
  gold_chat_review_pending?: GoldChatReviewPendingInfo | null;
  gold_chat_recovery?: {
    candidate: StoryContent;
    revision: string | null;
    reason?: string;
  } | null;
  id?: number;
  source_id: string;
  url?: string;
  title?: string;
  bili_title?: string;
  mechanism?: string;
  structure_type?: string;
  status?: string;
  conflict_core?: string;
  auto_score?: number;
  gold_chat_daily_story_id?: number | null;
  audit?: GoldStoryAudit | null;
  collect_error?: GoldStoryCollectionError | null;
  dump: GoldStoryDump;
  has_gold_chat: boolean;
  gold_chat?: GoldChatPayload | null;
  gold_chat_error?: GoldChatErrorInfo | null;
  gold_chat_converting?: boolean;
}

export interface GoldStoryTranscript {
  id?: number;
  source_id: string;
  title?: string;
  url?: string;
  transcript_backend?: string;
  transcript_path?: string | null;
  transcript_repaired_path?: string | null;
  transcript_repair_confidence?: number;
  transcript_speakers?: string[];
  transcript_repair_notes?: string;
  has_transcript: boolean;
  has_repaired: boolean;
  transcript_raw: string;
  transcript_repaired: string;
  transcript: string;
  transcript_raw_chars: number;
  transcript_repaired_chars: number;
  transcript_chars: number;
}

/** @deprecated 兼容旧引用，请用 GoldStoryDetail */
export type GoldChatExport = GoldStoryDetail;

export interface GoldChatImportResult {
  action: "insert" | "update" | "skip";
  reason?: string;
  source_id?: string;
  gold_story_id?: number;
  daily_story_id?: number;
  theme?: string;
  story_type?: string;
  daily_story?: StoryContent;
  status?: string;
  production_reasons?: string[];
}

export interface GoldChatConvertResult {
  action: "ok" | "skip";
  reason?: string;
  source_id?: string;
  gold_story_id?: number;
  chat_chars?: number;
  chat_lines?: number;
  scene_title?: string;
  daily_story?: StoryContent;
  export?: GoldChatExport;
}

export interface GoldChatBatchResult {
  workflow: string;
  requested: number;
  selected: number;
  ok: number;
  skipped: number;
  failed: number;
  export_dir?: string;
  results: Array<{
    source_id: string;
    gold_story_id?: number;
    title?: string;
    action: string;
    reason?: string;
    error?: string;
    chat_chars?: number;
    chat_lines?: number;
  }>;
  batch_report?: { json?: string; markdown?: string };
}

export type GoldStoryCollectStatus = "idle" | "running" | "done" | "error";

/** 采集任务状态（含入队 / 异步 OCR 进度） */
export interface GoldStoryCollectResult {
  workflow: string;
  status: GoldStoryCollectStatus;
  max?: number;
  target?: number;
  sample_limit?: number;
  rounds?: number;
  shortfall?: number;
  stop_reason?: string;
  /** enqueue | enqueued | process | done */
  phase?: string;
  candidates?: number;
  /** H0/H1 已 pending 入库条数 */
  enqueued?: number;
  /** 队列已处理条数（OCR+结构化） */
  processed?: number;
  inserted?: number;
  inserted_rejected?: number;
  gate_rejected?: number;
  skipped?: number;
  failed?: number;
  candidates_file?: string;
  error?: string | null;
  started_at?: number;
  finished_at?: number;
  results?: Array<{
    source_id?: string;
    title?: string;
    action: string;
    reason?: string;
    status?: string;
    id?: number;
    error?: string;
  }>;
}

export type GoldStoryReimportStatus = GoldStoryCollectStatus;

export interface GoldStoryReimportResult {
  workflow: string;
  status: GoldStoryReimportStatus;
  ids?: number[];
  source_ids?: string[];
  force_transcript?: boolean;
  requested?: number;
  processed?: number;
  processing_id?: number | null;
  processing_source_id?: string | null;
  queued_ids?: number[];
  queued_source_ids?: string[];
  updated?: number;
  inserted?: number;
  rejected?: number;
  skipped?: number;
  failed?: number;
  ok?: number;
  error?: string | null;
  started_at?: number;
  finished_at?: number;
  results?: Array<{
    source_id?: string;
    title?: string;
    action: string;
    reason?: string;
    status?: string;
    id?: number;
    error?: string;
  }>;
}

export { formatDailyStoryType };

export function formatAutoScore(score?: number | null): string {
  if (score == null || Number.isNaN(score)) return "-";
  return score.toFixed(2);
}

/** 列表「对话稿」列：已导出时显示 结构分|好笑分 */
export function formatGoldChatQualityScores(
  structureScore?: number | null,
  humorScore?: number | null,
): string {
  const fmt = (v?: number | null) =>
    v == null || Number.isNaN(v) ? "-" : String(Math.round(v));
  return `${fmt(structureScore)}|${fmt(humorScore)}`;
}

export async function listGoldChats(params: {
  /** 状态筛选，多选时用逗号分隔；不传表示全部 */
  status?: string;
  /** true=已导入日常故事；false=未导入 */
  has_story?: boolean;
  /** 排除已归档条目 */
  exclude_archived?: boolean;
  limit?: number;
  offset?: number;
} = {}): Promise<GoldChatListResponse> {
  const response = await api.get<GoldChatListResponse>(
    "/v_factory/api/gold_chat/list",
    { params },
  );
  return response.data;
}

export async function getGoldChat(params: {
  id?: number;
  sourceId?: string;
}): Promise<GoldStoryDetail> {
  const response = await api.get<GoldStoryDetail>(
    "/v_factory/api/gold_chat/get",
    {
      params: {
        id: params.id,
        source_id: params.sourceId,
      },
    },
  );
  return response.data;
}

export async function getGoldStoryTranscript(params: {
  id?: number;
  sourceId?: string;
}): Promise<GoldStoryTranscript> {
  const response = await api.get<GoldStoryTranscript>(
    "/v_factory/api/gold_chat/transcript",
    {
      params: {
        id: params.id,
        source_id: params.sourceId,
      },
    },
  );
  return response.data;
}

export interface GoldChatConvertStatus {
  workflow?: string;
  status: "running" | "idle" | string;
  ids: number[];
  source_ids: string[];
}

interface GoldChatTask<T> {
  task_id: string;
  gold_story_id: number;
  status: "queued" | "running" | "succeeded" | "failed";
  result?: T;
  error?: string;
  expires_at: number;
}

async function waitGoldChatTask<T>(initial: GoldChatTask<T>): Promise<T> {
  let task = initial;
  let queryFailures = 0;
  while (task.status === "queued" || task.status === "running") {
    await new Promise((resolve) => setTimeout(resolve, Math.min(2000 * (queryFailures + 1), 10000)));
    try {
      const response = await api.get<GoldChatTask<T>>("/v_factory/api/gold_chat/convert", {
        params: { id: task.gold_story_id, task_id: task.task_id },
        timeout: 15000,
      });
      task = response.data;
      queryFailures = 0;
    } catch {
      queryFailures += 1;
      if (queryFailures >= 5 || Date.now() > task.expires_at * 1000 + 60000) {
        throw new Error("暂时无法查询转换结果，后台任务可能仍在运行。请刷新查看，勿重复重转。");
      }
    }
  }
  if (task.status === "failed") throw new Error(task.error || "转换失败");
  if (task.status !== "succeeded") throw new Error("转换任务状态异常，请刷新查看。");
  if (!task.result) throw new Error("转换任务没有返回结果，请刷新查看。");
  return task.result;
}

function requireGoldChatResult(result: GoldChatConvertResult): GoldChatConvertResult {
  if (!result || (result.action !== "ok" && result.action !== "skip")) {
    throw new Error("转换没有返回有效的成稿结果，请刷新查看。");
  }
  if (result.action === "ok" &&
      (!Number.isInteger(result.chat_lines) || (result.chat_lines ?? 0) <= 0)) {
    throw new Error("转换结果缺少有效对白，尚未确认生成成功，请刷新查看。");
  }
  return result;
}

export async function getGoldChatConvertStatus(): Promise<GoldChatConvertStatus> {
  const response = await api.get<GoldChatConvertStatus>(
    "/v_factory/api/gold_chat/convert",
  );
  return response.data;
}

export async function reviewGoldChatCandidate(id: number, revision: string): Promise<GoldChatConvertResult> {
  const response = await api.post<GoldChatTask<GoldChatConvertResult>>(
    "/v_factory/api/gold_chat/review", { id, revision }, { timeout: 30000 },
  );
  return requireGoldChatResult(await waitGoldChatTask(response.data));
}

export async function convertGoldChat(params: {
  id?: number;
  sourceId?: string;
  force?: boolean;
}): Promise<GoldChatConvertResult> {
  const response = await api.post<GoldChatTask<GoldChatConvertResult>>(
    "/v_factory/api/gold_chat/convert",
    {
      id: params.id,
      source_id: params.sourceId,
      force: params.force ?? false,
      async: true,
    },
    { timeout: 30000 },
  );
  return requireGoldChatResult(await waitGoldChatTask(response.data));
}

export interface GoldStoryDeleteResult {
  deleted: number;
  ids: number[];
  files_removed: number;
  results: Array<{
    id: number;
    source_id?: string;
    action: string;
    error?: string;
  }>;
}

export async function deleteGoldStories(ids: number[]): Promise<GoldStoryDeleteResult> {
  const response = await api.post<GoldStoryDeleteResult>(
    "/v_factory/api/gold_chat/delete",
    { ids },
  );
  return response.data;
}

export async function collectGoldStories(params: {
  max?: number;
} = {}): Promise<GoldStoryCollectResult> {
  const response = await api.post<GoldStoryCollectResult>(
    "/v_factory/api/gold_chat/collect",
    { max: params.max ?? 10 },
  );
  return response.data;
}

export async function getGoldStoryCollectStatus(): Promise<GoldStoryCollectResult> {
  const response = await api.get<GoldStoryCollectResult>(
    "/v_factory/api/gold_chat/collect",
  );
  return response.data;
}

export async function reimportGoldStories(params: {
  ids?: number[];
  sourceId?: string;
  sourceIds?: string[];
  forceTranscript?: boolean;
} = {}): Promise<GoldStoryReimportResult> {
  const response = await api.post<GoldStoryReimportResult>(
    "/v_factory/api/gold_chat/reimport",
    {
      ids: params.ids,
      source_id: params.sourceId,
      source_ids: params.sourceIds,
      force_transcript: params.forceTranscript ?? true,
    },
  );
  return response.data;
}

export async function getGoldStoryReimportStatus(): Promise<GoldStoryReimportResult> {
  const response = await api.get<GoldStoryReimportResult>(
    "/v_factory/api/gold_chat/reimport",
  );
  return response.data;
}

export async function batchConvertGoldChat(params: {
  max?: number;
  status?: string;
  ids?: number[];
  sourceIds?: string[];
  force?: boolean;
} = {}): Promise<GoldChatBatchResult> {
  const response = await api.post<GoldChatTask<GoldChatBatchResult> | GoldChatBatchResult>(
    "/v_factory/api/gold_chat/batch",
    {
      max: params.max ?? 10,
      status: params.status ?? "active",
      ids: params.ids,
      source_ids: params.sourceIds,
      force: params.force ?? false,
      async: true,
    },
    { timeout: 30000 },
  );
  return "task_id" in response.data ? waitGoldChatTask(response.data) : response.data;
}

export async function importGoldChat(params: {
  id?: number;
  sourceId?: string;
  force?: boolean;
}): Promise<GoldChatImportResult> {
  const response = await api.post<GoldChatImportResult>(
    "/v_factory/api/gold_chat/import",
    {
      id: params.id,
      source_id: params.sourceId,
      force: params.force ?? false,
    },
  );
  return response.data;
}

export async function restoreGoldStories(
  ids: number[],
  fromStatus: "archived" | "rejected",
): Promise<GoldStoryRestoreResult> {
  const response = await api.post<GoldStoryRestoreResult>(
    "/v_factory/api/gold_chat/restore",
    { ids, from_status: fromStatus },
  );
  return response.data;
}

export interface GoldStoryRestoreResult {
  restored: number;
  skipped: number;
  ids: number[];
  results: Array<{
    id: number;
    source_id?: string;
    action: string;
    status?: string;
    prev_status?: string | null;
    reason?: string;
    error?: string;
  }>;
}

export interface GoldStoryArchiveResult {
  archived: number;
  skipped: number;
  ids: number[];
  results: Array<{
    id: number;
    source_id?: string;
    action: string;
    status?: string;
    prev_status?: string | null;
    reason?: string;
    error?: string;
  }>;
}

export async function archiveGoldStories(ids: number[]): Promise<GoldStoryArchiveResult> {
  const response = await api.post<GoldStoryArchiveResult>(
    "/v_factory/api/gold_chat/archive",
    { ids },
  );
  return response.data;
}

export interface GoldStoryRejectResult {
  rejected: number;
  skipped: number;
  ids: number[];
  results: Array<{
    id: number;
    source_id?: string;
    action: string;
    status?: string;
    prev_status?: string | null;
    reason?: string;
    error?: string;
  }>;
}

export async function rejectGoldStories(ids: number[]): Promise<GoldStoryRejectResult> {
  const response = await api.post<GoldStoryRejectResult>(
    "/v_factory/api/gold_chat/reject",
    { ids },
  );
  return response.data;
}

export function calcChatChars(dialogue?: DialogueLine[]): number {
  if (!dialogue?.length) return 0;
  return dialogue.reduce((sum, d) => sum + (d.line?.length || 0), 0);
}
