<template>
  <div>
    <div class="mb-4 flex flex-wrap items-center gap-3">
      <el-button type="primary" size="small" :disabled="loading" @click="fetchItems()">
        <el-icon>
          <Refresh />
        </el-icon>
      </el-button>
      <el-button type="primary" size="small" :loading="collecting" @click="handleCollect">
        {{ collectButtonLabel }}
      </el-button>
      <el-button type="primary" size="small" :disabled="!selectedIds.length || batching || reimporting" :loading="importing" @click="handleImportDaily">
        导入日常故事
      </el-button>
      <el-button type="success" size="small" :loading="reimporting" @click="handleImportBV">
        从BV导入
      </el-button>
      <el-button type="primary" size="small" :disabled="!selectedIds.length" :loading="batching" @click="handleBatchConvert">
        转对话{{ selectedIds.length ? `（${selectedIds.length}）` : "" }}
      </el-button>
      <el-button type="danger" size="small" :disabled="!selectedIds.length" :loading="deleting" @click="handleBatchDelete">
        删除{{ selectedIds.length ? `（${selectedIds.length}）` : "" }}
      </el-button>
      <el-checkbox v-model="batchForce" size="small">已导出也重跑</el-checkbox>
      <el-select v-model="filterStatuses" multiple clearable collapse-tags collapse-tags-tooltip :max-collapse-tags="1"
        placeholder="全部状态" aria-label="状态筛选" size="small" style="width: 160px" @change="onFilterChange">
        <el-option v-for="status in STORY_STATUSES" :key="status" :value="status"
          :label="formatStoryStatus(status)" />
      </el-select>
      <el-radio-group v-model="filterHasStory" size="small" @change="onFilterChange">
        <el-radio-button value="">全部</el-radio-button>
        <el-radio-button value="yes">已导入日常</el-radio-button>
        <el-radio-button value="no">未导入日常</el-radio-button>
      </el-radio-group>
      <span v-if="collecting && collectProgressText" class="text-xs text-gray-500">
        {{ collectProgressText }}
      </span>
      <span v-if="reimporting && reimportProgressText" class="text-xs text-gray-500">
        {{ reimportProgressText }}
      </span>
    </div>

    <el-table ref="tableRef" :data="items" row-key="id" stripe class="w-full gold-chat-table" v-loading="loading" row-class-name="gold-chat-row"
      @selection-change="onSelectionChange" @row-click="onRowClick" @row-dblclick="viewItem">
      <el-table-column type="selection" width="30" />
      <el-table-column prop="id" label="ID" width="60" />
      <el-table-column label="状态" width="100" align="center">
        <template #default="{ row }">
          <el-tooltip :disabled="!getRowStatusTooltip(row)" placement="top" :show-after="300">
            <template #content>
              <div class="max-w-md whitespace-pre-wrap wrap-break-word text-xs">
                {{ getRowStatusTooltip(row) }}
              </div>
            </template>
            <el-tag disable-transitions :type="getRowStatus(row).type" size="small">
              {{ getRowStatus(row).label }}
            </el-tag>
          </el-tooltip>
        </template>
      </el-table-column>
      <el-table-column prop="source_id" label="BV" width="135" show-overflow-tooltip />
      <el-table-column prop="title" label="金故事标题" min-width="160" show-overflow-tooltip />
      <el-table-column label="结构" width="120">
        <template #default="{ row }">
          {{ formatDailyStoryType(row.structure_type) }}
        </template>
      </el-table-column>
      <el-table-column label="评分" width="60" align="center">
        <template #default="{ row }">
          {{ formatAutoScore(row.auto_score) }}
        </template>
      </el-table-column>
      <el-table-column label="对话稿" width="76" align="center">
        <template #default="{ row }">
          <el-tag disable-transitions v-if="isGoldChatConverting(row)" type="warning" size="small">
            <span class="inline-flex items-center gap-1">
              转换中
            </span>
          </el-tag>
          <el-tag disable-transitions v-else-if="row.gold_chat_stale" type="warning" size="small">需重转</el-tag>
          <el-tooltip
            v-else-if="row.gold_chat_error?.review_status === 'review_pending'"
            placement="top"
            :show-after="300"
          >
            <template #content>
              <div class="max-w-md whitespace-pre-wrap wrap-break-word text-xs">
                {{ row.gold_chat_error.error }}
              </div>
            </template>
            <el-tag disable-transitions type="warning" size="small" class="cursor-default">待审核</el-tag>
          </el-tooltip>
          <el-tooltip
            v-else-if="row.has_gold_chat"
            content="结构分|好笑分"
            placement="top"
            :show-after="300"
          >
            <el-tag disable-transitions type="success" size="small" class="cursor-default font-mono tabular-nums">
              {{ formatGoldChatQualityScores(row.structure_score, row.humor_score) }}
            </el-tag>
          </el-tooltip>
          <el-tooltip
            v-else-if="row.gold_chat_error?.error"
            placement="top"
            :show-after="300"
          >
            <template #content>
              <div class="max-w-md whitespace-pre-wrap wrap-break-word text-xs">
                {{ row.gold_chat_error.error }}
              </div>
            </template>
            <el-tag disable-transitions type="danger" size="small" class="cursor-default">失败</el-tag>
          </el-tooltip>
          <el-tag disable-transitions v-else type="info" size="small">未导出</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="场景" min-width="120" show-overflow-tooltip>
        <template #default="{ row }">
          {{ row.scene_title || "-" }}
        </template>
      </el-table-column>
      <el-table-column label="对白" width="90" align="center">
        <template #default="{ row }">
          <span v-if="row.has_gold_chat">
            {{ row.chat_lines ?? 0 }} / {{ row.chat_chars ?? 0 }}
          </span>
          <span v-else class="text-gray-400">-</span>
        </template>
      </el-table-column>
      <el-table-column label="日常故事" width="90" align="center">
        <template #default="{ row }">
          <router-link v-if="row.gold_chat_daily_story_id" :to="`/daily-story`" class="text-blue-600 hover:underline">
            #{{ row.gold_chat_daily_story_id }}
          </router-link>
          <span v-else class="text-gray-400">-</span>
        </template>
      </el-table-column>
      <el-table-column label="更新时间" width="150" align="center">
        <template #default="{ row }">
          <el-tooltip :content="row.updated_at || ''" placement="top" :disabled="!row.updated_at">
            <span>{{ row.updated_at ? formatUpdateTime(row.updated_at) : "-" }}</span>
          </el-tooltip>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="140" fixed="right">
        <template #default="{ row }">
          <div class="gold-chat-actions flex items-center gap-1">
            <el-button type="primary" link size="small" @click.stop="viewItem(row)">
              查看
            </el-button>
            <el-button
              v-if="row.status !== 'archived'"
              type="warning"
              link
              size="small"
              :loading="archivingId === row.id"
              @click.stop="handleArchiveOne(row)"
            >
              归档
            </el-button>
            <el-button type="danger" link size="small" :loading="deletingId === row.id"
              @click.stop="handleDeleteOne(row)">
              删除
            </el-button>
          </div>
        </template>
      </el-table-column>
    </el-table>

    <el-pagination v-model:current-page="page" v-model:page-size="pageSize" :total="total" :page-sizes="[15, 20, 50]"
      layout="sizes, prev, pager, next" class="mt-4 justify-start" @current-change="onPageChange"
      @size-change="onPageSizeChange" />

    <GoldChatDetail v-model="showDetail" :gold-story-id="currentId" :source-id="currentSourceId"
      @closed="onDetailClosed" @imported="fetchItems" @status-changed="fetchItems" @converting="onDetailConverting"
      @converted="onDetailConverted" @reimported="onDetailReimported"
      @open-transcript="openTranscriptFromDetail" />

    <GoldStoryTranscript v-model="showTranscript" :gold-story-id="transcriptId" :source-id="transcriptSourceId"
      :title="transcriptTitle" />
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from "vue";
import { Refresh } from "@element-plus/icons-vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { usePageRefresh } from "@/stores/app";
import { useErrorHandler } from "@/composables/useErrorHandler";
import GoldChatDetail from "@/views/gold_chat/dialogs/GoldChatDetail.vue";
import GoldStoryTranscript from "@/views/gold_chat/dialogs/GoldStoryTranscript.vue";
import {
  archiveGoldStories,
  batchConvertGoldChat,
  collectGoldStories,
  deleteGoldStories,
  formatAutoScore,
  formatCollectionFailure,
  formatDailyStoryType,
  formatGoldChatQualityScores,
  getGoldChatConvertStatus,
  getGoldStoryCollectStatus,
  getGoldStoryReimportStatus,
  importGoldChat,
  listGoldChats,
  reimportGoldStories,
  type GoldChatListItem,
  type GoldStoryCollectResult,
  type GoldStoryReimportResult,
} from "@/api/api-gold-chat";

function formatUpdateTime(value?: string): string {
  if (!value) return "-";
  return value.split(" ")[0];
}

const { handleError } = useErrorHandler();

const items = ref<GoldChatListItem[]>([]);
const tableRef = ref<any>(null);
const loading = ref(false);
const collecting = ref(false);
const reimporting = ref(false);
const importing = ref(false);
const POLL_INTERVAL_MS = 3000;
let collectPollTimer: ReturnType<typeof setInterval> | null = null;
let reimportPollTimer: ReturnType<typeof setInterval> | null = null;
let convertPollTimer: ReturnType<typeof setInterval> | null = null;
const batching = ref(false);
const deleting = ref(false);
const reimportBatchIds = ref<number[]>([]);
const reimportBatchSourceIds = ref<string[]>([]);
const reimportProcessed = ref(0);
const reimportRequested = ref(0);
const reimportProcessingId = ref<number | null>(null);
const reimportProcessingSourceId = ref<string | null>(null);
const convertingIds = ref<number[]>([]);
const convertingSourceIds = ref<string[]>([]);
const serverConvertingIds = ref<number[]>([]);
const serverConvertingSourceIds = ref<string[]>([]);
const archivingId = ref<number | null>(null);
const deletingId = ref<number | null>(null);
const selectedIds = ref<number[]>([]);
const showDetail = ref(false);
const showTranscript = ref(false);
const currentId = ref<number | null>(null);
const currentSourceId = ref<string | null>(null);
const transcriptId = ref<number | null>(null);
const transcriptSourceId = ref<string | null>(null);
const transcriptTitle = ref<string | null>(null);

const FILTER_HAS_STORY_KEY = "goldChatFilterHasStory";
const FILTER_HAS_STORY_VALUES = ["", "yes", "no"];
const FILTER_EXCLUDE_ARCHIVED_KEY = "goldChatFilterExcludeArchived";
const FILTER_STATUSES_KEY = "goldChatFilterStatuses";
const STORY_STATUSES = ["active", "pending", "processing", "failed", "rejected", "archived"];

function readStoredStatuses(): string[] {
  const raw = localStorage.getItem(FILTER_STATUSES_KEY);
  if (raw !== null) {
    try {
      const stored: unknown = JSON.parse(raw);
      if (Array.isArray(stored)) {
        return [...new Set(stored.filter((value): value is string =>
          typeof value === "string" && STORY_STATUSES.includes(value)))];
      }
    } catch {
      // Fall back to the previous archive preference if storage is invalid.
    }
  }
  return localStorage.getItem(FILTER_EXCLUDE_ARCHIVED_KEY) === "false"
    ? STORY_STATUSES.filter((status) => status !== "archived")
    : [];
}

function readStoredChoice(key: string, allowed: string[]): string {
  const raw = localStorage.getItem(key);
  if (raw == null) return "";
  return allowed.includes(raw) ? raw : "";
}

const PAGE_KEY = "goldChatPage";
const PAGE_SIZE_KEY = "goldChatPageSize";

function readStoredPositiveInt(key: string, fallback: number): number {
  const raw = Number.parseInt(localStorage.getItem(key) || "", 10);
  return Number.isFinite(raw) && raw > 0 ? raw : fallback;
}

const page = ref(readStoredPositiveInt(PAGE_KEY, 1));
const pageSize = ref(readStoredPositiveInt(PAGE_SIZE_KEY, 15));
const total = ref(0);
const filterHasStory = ref(readStoredChoice(FILTER_HAS_STORY_KEY, FILTER_HAS_STORY_VALUES));
const filterStatuses = ref<string[]>(readStoredStatuses());
const batchForce = ref(false);
const collectPhase = ref("");
const collectEnqueued = ref(0);
const collectProcessed = ref(0);
const collectCandidates = ref(0);
const collectPassed = ref(0);
const collectTarget = ref(0);

/** 翻页状态跟着 localStorage 走，刷新页面/轮询自动刷新都不会跳回第一页 */
function persistPage() {
  localStorage.setItem(PAGE_KEY, String(page.value));
}

const collectButtonLabel = computed(() => {
  if (!collecting.value) return "采集（目标通过 10 条）";
  if (collectTarget.value) return `采集中：通过 ${collectPassed.value}/${collectTarget.value}`;
  if (collectPhase.value === "enqueue" || collectPhase.value === "enqueued") {
    return `入队中 ${collectEnqueued.value}/${collectCandidates.value || "?"}`;
  }
  if (collectPhase.value === "process") {
    return `转写中 ${collectProcessed.value}/${collectEnqueued.value || "?"}`;
  }
  return "采集中…";
});

const collectProgressText = computed(() => {
  if (!collecting.value) return "";
  if (collectTarget.value) {
    return `候选 ${collectCandidates.value}，已处理 ${collectProcessed.value}，通过 ${collectPassed.value}/${collectTarget.value}；不合格自动补采`;
  }
  if (collectPhase.value === "enqueue" || collectPhase.value === "enqueued") {
    return `已入队 ${collectEnqueued.value}，随后转写与审核`;
  }
  if (collectPhase.value === "process") {
    return `队列处理 ${collectProcessed.value}/${collectEnqueued.value || collectCandidates.value || "?"}`;
  }
  return "";
});

const reimportProgressText = computed(() => {
  if (!reimporting.value || reimportRequested.value <= 0) return "";
  const total = reimportRequested.value;
  const done = Math.min(reimportProcessed.value, total);
  const current = Math.min(done + 1, total);
  if (done >= total) return `重新导入完成 ${total}/${total}`;
  const curLabel =
    reimportProcessingId.value != null
      ? `#${reimportProcessingId.value}`
      : reimportProcessingSourceId.value
        ? extractBv(reimportProcessingSourceId.value)
        : "?";
  return `重新导入 ${current}/${total}（${curLabel}）`;
});

function formatStoryStatus(status: string): string {
  if (status === "pending") return "排队中";
  if (status === "processing") return "处理中";
  if (status === "failed") return "处理失败";
  if (status === "active") return "通过";
  if (status === "rejected") return "未入选";
  if (status === "archived") return "归档";
  if (status === "promoted") return "晋升";
  if (status === "retired") return "淘汰";
  return status || "-";
}

function statusTagType(
  status: string,
): "success" | "danger" | "warning" | "info" {
  if (status === "active" || status === "promoted") return "success";
  if (status === "processing") return "warning";
  if (status === "failed") return "danger";
  if (status === "pending") return "info";
  if (status === "rejected") return "info";
  if (status === "archived") return "info";
  if (status === "retired") return "info";
  return "warning";
}

function extractBv(raw: string): string {
  const m = String(raw || "").match(/BV[\w]+/i);
  return m ? m[0].toUpperCase() : String(raw || "").trim();
}

function sourceIdsMatch(a: string | null | undefined, b: string | null | undefined): boolean {
  const left = extractBv(String(a || ""));
  const right = extractBv(String(b || ""));
  return !!left && left === right;
}

function clearReimportTargets() {
  reimportBatchIds.value = [];
  reimportBatchSourceIds.value = [];
  reimportProcessed.value = 0;
  reimportRequested.value = 0;
  reimportProcessingId.value = null;
  reimportProcessingSourceId.value = null;
}

function applyReimportProgress(res: GoldStoryReimportResult) {
  const ids = [...new Set((res.ids || []).map((id) => Number(id)).filter((id) => id > 0))];
  const sourceIds = [
    ...new Set(
      (res.source_ids || [])
        .map((s) => String(s || "").trim())
        .filter(Boolean),
    ),
  ];
  const total = ids.length + sourceIds.length;
  const processed = Math.max(
    0,
    Number(res.processed ?? 0),
    (res.results || []).length,
  );
  reimportBatchIds.value = ids;
  reimportBatchSourceIds.value = sourceIds;
  reimportProcessed.value = Math.min(processed, total);
  reimportRequested.value = Math.max(Number(res.requested ?? 0), total);

  let procId: number | null =
    res.processing_id != null && Number(res.processing_id) > 0
      ? Number(res.processing_id)
      : null;
  let procSource =
    String(res.processing_source_id || "").trim() || null;

  if (
    res.status === "running" &&
    reimportProcessed.value < reimportRequested.value &&
    !procId &&
    !procSource
  ) {
    if (reimportProcessed.value < ids.length) {
      procId = ids[reimportProcessed.value];
    } else {
      const srcIdx = reimportProcessed.value - ids.length;
      procSource = sourceIds[srcIdx] || null;
    }
  }

  reimportProcessingId.value = procId;
  reimportProcessingSourceId.value = procSource;
}

function initReimportJobTargets(opts: {
  ids?: number[] | null;
  sourceIds?: string[] | null;
}) {
  const ids = (opts.ids || []).map((id) => Number(id)).filter((id) => id > 0);
  const sourceIds = (opts.sourceIds || [])
    .map((s) => String(s || "").trim())
    .filter(Boolean);
  reimportBatchIds.value = [...new Set(ids)];
  reimportBatchSourceIds.value = [...new Set(sourceIds)];
  reimportProcessed.value = 0;
  reimportRequested.value = ids.length + sourceIds.length;
  reimportProcessingId.value = ids[0] ?? null;
  reimportProcessingSourceId.value = ids.length ? null : (sourceIds[0] ?? null);
}

function reimportWorkIndex(row: GoldChatListItem): number {
  const id = Number(row.id);
  const idIdx = reimportBatchIds.value.indexOf(id);
  if (idIdx >= 0) return idIdx;
  const sid = String(row.source_id || "").trim();
  const srcIdx = reimportBatchSourceIds.value.findIndex((raw) =>
    sourceIdsMatch(sid, raw),
  );
  if (srcIdx >= 0) return reimportBatchIds.value.length + srcIdx;
  return -1;
}

function isInReimportBatch(row: GoldChatListItem): boolean {
  return reimportWorkIndex(row) >= 0;
}

function isReimportProcessing(row: GoldChatListItem): boolean {
  if (!reimporting.value || !isInReimportBatch(row)) return false;
  const idx = reimportWorkIndex(row);
  return idx === reimportProcessed.value && idx < reimportRequested.value;
}

function isReimportQueued(row: GoldChatListItem): boolean {
  if (!reimporting.value || !isInReimportBatch(row)) return false;
  const idx = reimportWorkIndex(row);
  return idx > reimportProcessed.value;
}

function getRowStatus(row: GoldChatListItem): {
  label: string;
  type: "success" | "danger" | "warning" | "info";
} {
  if (reimporting.value && isInReimportBatch(row)) {
    const idx = reimportWorkIndex(row);
    if (idx >= 0 && idx < reimportProcessed.value) {
      return {
        label: formatStoryStatus(row.status),
        type: statusTagType(row.status),
      };
    }
    if (isReimportProcessing(row)) {
      return { label: "处理中", type: "warning" };
    }
    if (isReimportQueued(row)) {
      return { label: "排队中", type: "info" };
    }
  }
  return {
    label: formatStoryStatus(row.status),
    type: statusTagType(row.status),
  };
}

function getRowStatusTooltip(row: GoldChatListItem): string {
  if (row.status === "rejected") return row.review_outcome?.label || "";
  if (row.collect_error) {
    return [formatCollectionFailure(row.collect_error.stage), row.collect_error.error]
      .filter(Boolean)
      .join("\n");
  }
  return "";
}

function clearConvertingTargets() {
  convertingIds.value = [];
  convertingSourceIds.value = [];
}

function setConvertingTargets(opts: {
  ids?: number[] | null;
  sourceIds?: string[] | null;
}) {
  const ids = (opts.ids || []).filter((id) => Number.isFinite(id) && id > 0);
  const sourceIds = (opts.sourceIds || [])
    .map((s) => String(s || "").trim())
    .filter(Boolean);
  convertingIds.value = [...new Set([...convertingIds.value, ...ids])];
  convertingSourceIds.value = [
    ...new Set([...convertingSourceIds.value, ...sourceIds]),
  ];
}

function removeConvertingTargets(opts: {
  ids?: number[] | null;
  sourceIds?: string[] | null;
}) {
  const ids = new Set((opts.ids || []).filter((id) => Number.isFinite(id) && id > 0));
  const sourceIds = new Set(
    (opts.sourceIds || []).map((s) => String(s || "").trim()).filter(Boolean),
  );
  if (ids.size) {
    convertingIds.value = convertingIds.value.filter((id) => !ids.has(id));
  }
  if (sourceIds.size) {
    convertingSourceIds.value = convertingSourceIds.value.filter(
      (sid) => !sourceIds.has(sid),
    );
  }
}

function isGoldChatConverting(row: GoldChatListItem): boolean {
  if (row.gold_chat_converting) return true;
  if (convertingIds.value.includes(row.id)) return true;
  if (serverConvertingIds.value.includes(row.id)) return true;
  const sid = String(row.source_id || "").trim();
  if (!sid) return false;
  if (convertingSourceIds.value.includes(sid)) return true;
  return serverConvertingSourceIds.value.some((raw) => sourceIdsMatch(sid, raw));
}

function stopCollectPolling() {
  if (collectPollTimer != null) {
    clearInterval(collectPollTimer);
    collectPollTimer = null;
  }
}

function stopReimportPolling() {
  if (reimportPollTimer != null) {
    clearInterval(reimportPollTimer);
    reimportPollTimer = null;
  }
}

function stopConvertPolling() {
  if (convertPollTimer != null) {
    clearInterval(convertPollTimer);
    convertPollTimer = null;
  }
}

function formatCollectDone(res: GoldStoryCollectResult): string {
  const reasons: Record<string, string> = {
    target_reached: "目标达成", sample_limit: "达到采样上限", search_limit: "达到搜索上限",
    no_new_candidates: "连续未找到新素材", execution_error: "执行故障，已停止补采",
  };
  const ending = res.target != null
    ? `；${reasons[res.stop_reason || ""] || "采集结束"}，还差 ${res.shortfall ?? Math.max(0, res.target - (res.inserted ?? 0))} 条`
    : "";
  return (
    `采集完成：入队 ${res.enqueued ?? res.candidates ?? 0}，` +
    `通过 ${res.inserted ?? 0}，审拒 ${res.inserted_rejected ?? 0}，` +
    `门拒 ${res.gate_rejected ?? 0}，失败 ${res.failed ?? 0}${ending}`
  );
}

function notifyCollectDone(res: GoldStoryCollectResult) {
  const message = formatCollectDone(res);
  if ((res.shortfall ?? 0) > 0 || (res.failed ?? 0) > 0) ElMessage.warning(message);
  else ElMessage.success(message);
}

function applyCollectProgress(res: GoldStoryCollectResult) {
  collectPhase.value = String(res.phase || "");
  collectEnqueued.value = Number(res.enqueued || 0);
  collectProcessed.value = Number(res.processed || 0);
  collectCandidates.value = Number(res.candidates || 0);
  collectPassed.value = Number(res.inserted || 0);
  collectTarget.value = Number(res.target || 0);
}

function resetCollectProgress() {
  collectPhase.value = "";
  collectEnqueued.value = 0;
  collectProcessed.value = 0;
  collectCandidates.value = 0;
  collectPassed.value = 0;
  collectTarget.value = 0;
}

/** 采集任务启动时回第一页方便看新入队的 pending；轮询期间只回一次，别把用户翻的页顶掉 */
let collectListResetDone = false;

function showCollectListFilters(force = false) {
  if (collectListResetDone && !force) return;
  collectListResetDone = true;
  // 采集后应能看见 pending，避免「有故事/通过」筛掉
  page.value = 1;
  persistPage();
  if (filterHasStory.value === "yes") {
    filterHasStory.value = "";
    localStorage.setItem(FILTER_HAS_STORY_KEY, "");
  }
}

function clearCollectListFiltersReset() {
  collectListResetDone = false;
}

function formatReimportDone(res: GoldStoryReimportResult): string {
  return (
    `重新导入完成：成功 ${res.ok ?? 0}，覆盖 ${res.updated ?? 0}，` +
    `新建 ${res.inserted ?? 0}，未入选 ${res.rejected ?? 0}，跳过 ${res.skipped ?? 0}，失败 ${res.failed ?? 0}`
  );
}

function notifyReimportDone(res: GoldStoryReimportResult) {
  const message = formatReimportDone(res);
  if ((res.failed ?? 0) > 0 || (res.rejected ?? 0) > 0) ElMessage.warning(message);
  else ElMessage.success(message);
}

function startCollectPolling() {
  if (collectPollTimer != null) return;
  collectPollTimer = setInterval(() => {
    void pollCollectStatus();
  }, POLL_INTERVAL_MS);
}

function startReimportPolling() {
  if (reimportPollTimer != null) return;
  reimportPollTimer = setInterval(() => {
    void pollReimportStatus();
  }, POLL_INTERVAL_MS);
}

let convertPollErrorNotified = false;

function startConvertPolling() {
  if (convertPollTimer != null) return;
  convertPollTimer = setInterval(() => {
    void pollConvertStatus();
  }, POLL_INTERVAL_MS);
}

/** 上一拍转换中的 id 集合。null 表示还没问过状态接口。 */
let lastConvertKey: string | null = null;

async function pollConvertStatus() {
  try {
    const res = await getGoldChatConvertStatus();
    const ids = [...new Set((res.ids || []).map((id) => Number(id)).filter((id) => id > 0))];
    const sourceIds = [
      ...new Set((res.source_ids || []).map((s) => String(s || "").trim()).filter(Boolean)),
    ];
    serverConvertingIds.value = ids;
    serverConvertingSourceIds.value = sourceIds;
    const key = `${ids.join(",")}|${sourceIds.join(",")}`;
    const changed = lastConvertKey !== null && key !== lastConvertKey;
    const firstWithWork = lastConvertKey === null && (ids.length > 0 || sourceIds.length > 0);
    lastConvertKey = key;
    if (changed || firstWithWork) {
      await fetchItems({ quiet: true });
    }
  } catch (e) {
    if (!convertPollErrorNotified) {
      convertPollErrorNotified = true;
      handleError(e, "查询转换进度失败");
    }
    return;
  }
  convertPollErrorNotified = false;
}

async function fetchItems(opts?: { quiet?: boolean; allowPageClamp?: boolean }) {
  const quiet = opts?.quiet === true;
  const allowPageClamp = opts?.allowPageClamp !== false;
  const savedSelected = quiet ? [...selectedIds.value] : null;
  if (!quiet) loading.value = true;
  try {
    const res = await listGoldChats({
      limit: pageSize.value,
      offset: (page.value - 1) * pageSize.value,
      status: filterStatuses.value.length ? filterStatuses.value.join(",") : undefined,
      ...(filterHasStory.value === "yes"
        ? { has_story: true }
        : filterHasStory.value === "no"
          ? { has_story: false }
          : {}),
    });
    // 条数变少（删除/归档/改筛选）时回退到最后一页，避免停在空白页
    const maxPage = Math.max(1, Math.ceil(res.total / pageSize.value));
    if (allowPageClamp && page.value > maxPage) {
      page.value = maxPage;
      persistPage();
      return await fetchItems({ quiet, allowPageClamp: false });
    }
    items.value = res.items;
    total.value = res.total;
    if (savedSelected !== null) {
      await nextTick();
      selectedIds.value = savedSelected.filter((id) =>
        items.value.some((row) => row.id === id),
      );
      savedSelected.forEach((id) => {
        const row = items.value.find((r) => r.id === id);
        if (row) tableRef.value?.toggleRowSelection(row, true);
      });
    }
  } catch (e) {
    handleError(e, "加载 gold_chat 列表失败");
  } finally {
    if (!quiet) loading.value = false;
  }
}

async function pollCollectStatus() {
  try {
    const res = await getGoldStoryCollectStatus();
    applyCollectProgress(res);
    if (res.status === "running") {
      collecting.value = true;
      showCollectListFilters();
      await fetchItems({ quiet: true });
      startCollectPolling();
      return;
    }
    const wasCollecting = collecting.value;
    collecting.value = false;
    stopCollectPolling();
    clearCollectListFiltersReset();
    if (!wasCollecting) {
      resetCollectProgress();
      return;
    }
    // 采集结束只刷新当前页，不把用户翻到的页顶回第一页
    await fetchItems({ quiet: true });
    if (res.status === "error") {
      ElMessage.error(res.error || "采集失败");
      resetCollectProgress();
      return;
    }
    if (res.status === "done") {
      notifyCollectDone(res);
      resetCollectProgress();
    }
  } catch (e) {
    handleError(e, "查询采集进度失败");
  }
}

async function pollReimportStatus() {
  try {
    const res = await getGoldStoryReimportStatus();
    if (res.status === "running") {
      reimporting.value = true;
      applyReimportProgress(res);
      await fetchItems({ quiet: true });
      startReimportPolling();
      return;
    }
    const wasReimporting = reimporting.value;
    reimporting.value = false;
    clearReimportTargets();
    stopReimportPolling();
    if (!wasReimporting) return;
    await fetchItems({ quiet: true });
    if (res.status === "error") {
      ElMessage.error(res.error || "重新导入失败");
      return;
    }
    if (res.status === "done") {
      notifyReimportDone(res);
    }
  } catch (e) {
    handleError(e, "查询重新导入进度失败");
  }
}

function onFilterChange() {
  localStorage.setItem(FILTER_HAS_STORY_KEY, filterHasStory.value);
  localStorage.setItem(FILTER_STATUSES_KEY, JSON.stringify(filterStatuses.value));
  page.value = 1;
  persistPage();
  selectedIds.value = [];
  void fetchItems();
}

function onPageChange() {
  persistPage();
  selectedIds.value = [];
  void fetchItems();
}

function onPageSizeChange() {
  page.value = 1;
  persistPage();
  selectedIds.value = [];
  localStorage.setItem(PAGE_SIZE_KEY, String(pageSize.value));
  void fetchItems();
}

function onSelectionChange(rows: GoldChatListItem[]) {
  selectedIds.value = rows.map((r) => r.id);
}

function onRowClick(row: GoldChatListItem, _column: unknown, event: MouseEvent) {
  const target = event.target as HTMLElement | null;
  if (target?.closest(".el-checkbox, .el-button, a")) return;
  viewItem(row);
}

function openTranscriptFromDetail(payload: {
  id?: number | null;
  sourceId?: string | null;
  title?: string | null;
}) {
  transcriptId.value = payload.id ?? null;
  transcriptSourceId.value = payload.sourceId ?? null;
  transcriptTitle.value = payload.title ?? null;
  showTranscript.value = true;
}

function onDetailConverting(payload?: {
  id?: number | null;
  sourceId?: string | null;
}) {
  setConvertingTargets({
    ids: payload?.id != null ? [payload.id] : currentId.value != null ? [currentId.value] : [],
    sourceIds: payload?.sourceId
      ? [payload.sourceId]
      : currentSourceId.value
        ? [currentSourceId.value]
        : [],
  });
}

function onDetailConverted(payload?: {
  id?: number | null;
  sourceId?: string | null;
}) {
  if (payload?.id != null || payload?.sourceId) {
    removeConvertingTargets({
      ids: payload?.id != null ? [payload.id] : undefined,
      sourceIds: payload?.sourceId ? [payload.sourceId] : undefined,
    });
  } else {
    clearConvertingTargets();
  }
  void fetchItems({ quiet: true });
}

function onDetailClosed() {
  void fetchItems({ quiet: true });
}

function onDetailReimported() {
  reimporting.value = true;
  initReimportJobTargets({
    ids: currentId.value != null ? [currentId.value] : [],
    sourceIds: currentSourceId.value ? [currentSourceId.value] : [],
  });
  startReimportPolling();
  void fetchItems({ quiet: true });
}

function viewItem(row: GoldChatListItem) {
  currentId.value = row.id;
  currentSourceId.value = row.source_id;
  showDetail.value = true;
}

async function handleArchiveOne(row: GoldChatListItem) {
  if (row.status === "archived") return;
  try {
    await ElMessageBox.confirm(
      `确定归档「${row.title || row.source_id}」？仅改状态，不删文件。`,
      "归档金故事",
      { type: "warning" },
    );
  } catch {
    return;
  }
  archivingId.value = row.id;
  try {
    const res = await archiveGoldStories([row.id]);
    if (res.archived > 0) {
      ElMessage.success("已归档");
    } else {
      ElMessage.warning("未归档任何记录");
    }
    await fetchItems();
  } catch (e) {
    handleError(e, "归档失败");
  } finally {
    archivingId.value = null;
  }
}

async function handleDeleteOne(row: GoldChatListItem) {
  try {
    await ElMessageBox.confirm(
      `确定删除「${row.title || row.source_id}」？关联逐字稿与导出文件将一并删除。`,
      "删除金故事",
      { type: "warning" },
    );
  } catch {
    return;
  }
  deletingId.value = row.id;
  try {
    const res = await deleteGoldStories([row.id]);
    if (res.deleted > 0) {
      ElMessage.success("已删除");
    } else {
      ElMessage.warning("未删除任何记录");
    }
    await fetchItems();
  } catch (e) {
    handleError(e, "删除失败");
  } finally {
    deletingId.value = null;
  }
}

async function handleBatchDelete() {
  if (!selectedIds.value.length) return;
  const n = selectedIds.value.length;
  try {
    await ElMessageBox.confirm(
      `确定删除选中的 ${n} 条金故事？关联逐字稿与导出文件将一并删除。`,
      "批量删除",
      { type: "warning" },
    );
  } catch {
    return;
  }
  deleting.value = true;
  try {
    const res = await deleteGoldStories(selectedIds.value);
    ElMessage.success(`已删除 ${res.deleted} 条`);
    selectedIds.value = [];
    await fetchItems();
  } catch (e) {
    handleError(e, "批量删除失败");
  } finally {
    deleting.value = false;
  }
}

async function handleBatchConvert() {
  if (!selectedIds.value.length) return;
  const n = selectedIds.value.length;
  const hasExported = items.value.some(
    (row) => selectedIds.value.includes(row.id) && row.has_gold_chat,
  );
  if (hasExported && !batchForce.value) {
    try {
      await ElMessageBox.confirm(
        `选中 ${n} 条中有已导出项，未勾选「已导出也重跑」将跳过它们。继续？`,
        "批量转换",
        { type: "info" },
      );
    } catch {
      return;
    }
  } else {
    try {
      await ElMessageBox.confirm(
        `将转换选中的 ${n} 条金故事为 gold_chat，继续？`,
        "批量转换",
        { type: "info" },
      );
    } catch {
      return;
    }
  }
  batching.value = true;
  setConvertingTargets({
    ids: selectedIds.value,
    sourceIds: items.value
      .filter((row) => selectedIds.value.includes(row.id))
      .map((row) => String(row.source_id || "").trim())
      .filter(Boolean),
  });
  try {
    const res = await batchConvertGoldChat({
      ids: selectedIds.value,
      max: n,
      force: batchForce.value,
    });
    ElMessage.success(`完成：成功 ${res.ok}，跳过 ${res.skipped}，失败 ${res.failed}`);
    await fetchItems();
  } catch (e) {
    handleError(e, "批量转换失败");
  } finally {
    batching.value = false;
    clearConvertingTargets();
  }
}

async function startReimportJob(params: {
  ids?: number[];
  sourceId?: string;
}) {
  reimporting.value = true;
  initReimportJobTargets({
    ids: params.ids,
    sourceIds: params.sourceId ? [params.sourceId] : [],
  });
  try {
    const res = await reimportGoldStories({
      ids: params.ids,
      sourceId: params.sourceId,
      forceTranscript: true,
    });
    if (res.status === "running") {
      applyReimportProgress(res);
      ElMessage.success("已开始从 BV 重新导入，完成后列表会自动刷新");
      startReimportPolling();
      return;
    }
    reimporting.value = false;
    clearReimportTargets();
    notifyReimportDone(res);
    await fetchItems();
  } catch (e) {
    reimporting.value = false;
    clearReimportTargets();
    handleError(e, "重新导入失败");
  }
}

async function handleImportBV() {
  if (selectedIds.value.length) {
    const n = selectedIds.value.length;
    try {
      await ElMessageBox.confirm(
        `将从 BV 重跑转写与结构化，覆盖选中的 ${n} 条金稿。` +
        "已导出的 gold_chat 不会自动重转。继续？",
        "批量重新导入",
        { type: "warning" },
      );
    } catch {
      return;
    }
    await startReimportJob({ ids: [...selectedIds.value] });
    return;
  }
  let raw = "";
  try {
    const { value } = await ElMessageBox.prompt(
      "输入 BV 号或 B 站视频链接。已入库的会覆盖金稿，未入库的会新导入。",
      "从 BV 导入",
      {
        inputPlaceholder: "BV1xxxx 或视频链接",
        confirmButtonText: "开始导入",
        inputValidator: (val: string) => {
          if (!String(val || "").trim()) return "请输入 BV 号";
          return true;
        },
      },
    );
    raw = String(value || "").trim();
  } catch {
    return;
  }
  if (!raw) return;
  await startReimportJob({ sourceId: raw });
}

async function handleImportDaily() {
  if (importing.value) return;
  const targets = [...new Set(selectedIds.value)].map((id) => ({
    id,
    force: !!items.value.find((row) => row.id === id)?.gold_chat_daily_story_id,
  }));
  if (!targets.length) return;
  const existing = targets.filter((target) => target.force).length;
  try {
    await ElMessageBox.confirm(
      `将把选中的 ${targets.length} 条故事的对话稿导入日常故事。` +
        (existing ? `其中 ${existing} 条已导入，将更新对应日常故事的稿子。` : "") +
        "未生成或已过期的对话稿无法导入；缺少有效审核结果的稿子导入后仍需审核。继续？",
      "导入日常故事",
      { type: existing ? "warning" : "info", confirmButtonText: "开始导入" },
    );
  } catch {
    return;
  }
  importing.value = true;
  let imported = 0;
  let pendingReview = 0;
  let skipped = 0;
  const failures: number[] = [];
  let firstError: unknown;
  try {
    for (const target of targets) {
      try {
        const res = await importGoldChat(target);
        if (res.action === "skip") skipped += 1;
        else {
          imported += 1;
          if (res.status === "review_pending") pendingReview += 1;
        }
      } catch (error) {
        if (!failures.length) firstError = error;
        failures.push(target.id);
      }
    }
    const summary = `导入日常故事完成：成功 ${imported}（待审核 ${pendingReview}），跳过 ${skipped}，失败 ${failures.length}`;
    if (failures.length) {
      handleError(firstError, `${summary}；失败条目：${failures.map((id) => `#${id}`).join("、")}（首条失败原因）`);
    } else {
      ElMessage.success(summary);
    }
    await fetchItems();
  } finally {
    importing.value = false;
  }
}

async function handleCollect() {
  try {
    await ElMessageBox.confirm(
      "目标采集 10 条审核通过的金故事。不合格素材自动补采，最多处理 30 条候选；连续无新素材或执行故障时提前停止。后台进行，继续？",
      "采集金故事",
      { type: "info" },
    );
  } catch {
    return;
  }
  collecting.value = true;
  showCollectListFilters(true);
  try {
    const res = await collectGoldStories({ max: 10 });
    applyCollectProgress(res);
    if (res.status === "running") {
      ElMessage.success("已开始采集：先入队，再异步转写");
      startCollectPolling();
      await fetchItems({ quiet: true });
      return;
    }
    collecting.value = false;
    notifyCollectDone(res);
    resetCollectProgress();
    await fetchItems();
  } catch (e) {
    collecting.value = false;
    resetCollectProgress();
    handleError(e, "采集失败");
  }
}

onMounted(() => {
  void fetchItems();
  void pollCollectStatus();
  void pollReimportStatus();
  startConvertPolling();
  void pollConvertStatus();
});
onUnmounted(() => {
  stopCollectPolling();
  stopReimportPolling();
  stopConvertPolling();
});
usePageRefresh(() => void fetchItems({ quiet: true }));
</script>

<style scoped>
:deep(.gold-chat-actions .el-button + .el-button) {
  margin-left: 0;
}

:deep(.gold-chat-row) {
  cursor: pointer;
}
</style>
