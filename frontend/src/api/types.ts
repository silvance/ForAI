// Shapes returned by the backend API (backend/forai/api/*). Kept close to the wire format.

export interface ExaminerProfile {
  name: string;
  examiner_id: string;
  organization: string;
}

export type ProviderKind = "ollama" | "openai_compatible";

export interface InferenceSettings {
  provider: ProviderKind;
  base_url: string;
  api_key_set?: boolean;
  api_key?: string | null;
  chat_model: string;
  embedding_model: string;
  /** The model that is given pictures; empty: none. */
  vision_model: string;
  num_ctx: number;
  max_output_tokens: number;
  temperature: number;
  seed: number | null;
  think: boolean | null;
  keep_alive: string;
  connect_timeout_s: number;
  request_timeout_s: number;
  wait_for_server_s: number;
  embed_batch_size: number;
  max_concurrent_generations: number;
  embed_document_prefix: string;
  embed_query_prefix: string;
  retrieval_top_k: number;
  history_turns: number;
}

export interface ActiveJob {
  case_uuid: string;
  job_id: number;
  kind: string;
  current: number;
  total: number;
  message: string;
}

export interface Status {
  version: string;
  examiner: ExaminerProfile;
  examiner_set: boolean;
  inference: {
    provider: string;
    base_url: string;
    chat_model: string;
    embedding_model: string;
    vision_model?: string;
    ok: boolean;
    version: string;
    detail: string;
    network: string;
    encrypted: boolean | null;
    // What the workbench did about a model server on this machine (start_ollama).
    started_here?: { state: string; sentence: string };
    running: { name: string; size?: number; size_vram?: number; expires_at?: string }[];
  };
  jobs: ActiveJob[];
  resources: {
    disk: { total: number; free: number } | null;
    memory: { total: number; available: number } | null;
  };
  policy: {
    allow_lan_inference: boolean;
    allow_public_inference: boolean;
    path_import_enabled: boolean;
    import_roots: string[];
    bind_host: string;
    inference_ca: { file: string; sha256: string } | null;
    start_ollama?: boolean;
  };
  data_dir: string;
}

export interface ModelInfo {
  name: string;
  digest: string;
  size: number;
  family: string;
  parameter_size: string;
  quantization: string;
  remote: boolean;
  capabilities: string[];
  context_length: number | null;
  embedding_length: number | null;
  selectable?: boolean;
}

export interface CaseListItem {
  case_uuid: string;
  case_number: string;
  name: string;
  status: "open" | "archived";
  created_at: string;
  updated_at: string;
}

export interface CaseInfo {
  case_uuid: string;
  case_number: string;
  name: string;
  description: string;
  examiner_name: string;
  examiner_id: string;
  organization: string;
  status: "open" | "archived";
  created_at: string;
  updated_at: string;
  created_with: string;
  counts: { evidence_items: number; datasets: number; artifacts: number; ai_runs: number };
  audit_head: { seq: number; hash: string };
}

export interface ExportResult {
  file_name: string;
  size: number;
  sha256: string;
  files: number;
  /** Things the archive does not contain, e.g. sources referenced in place. */
  warnings?: string[];
  audit_head: { seq: number; hash: string };
  download_url: string;
  directory: string;
}

export interface AuditVerification {
  ok: boolean;
  entries: number;
  head_seq: number;
  head_hash: string;
  ai_runs_checked: number;
  datasets_checked?: number;
  artifacts_checked?: number;
  /** Parts that could not be checked yet, e.g. an import that has not finished. */
  not_checked?: string[];
  /** Imports that were stopped and resumed: they have an entry for each time they ended. */
  resumed_imports?: string[];
  covers?: string[];
  does_not_cover?: string[];
  problems: Record<string, unknown>[];
  verified_at: string;
  note: string;
  matches_manifest_head?: boolean;
}

export interface EvidenceItem {
  id: number;
  evidence_number: string;
  description: string;
  item_type: string;
  notes: string;
  created_at: string;
  created_by: string;
  datasets?: number;
}

export interface SourceFile {
  id: number;
  evidence_item_id: number | null;
  original_filename: string;
  original_path: string | null;
  stored_path: string | null;
  size_bytes: number;
  sha256: string;
  detected_format: string;
  detected_encoding: string;
  registered_at: string;
  already_registered?: boolean;
  /** Where the file was registered before: under which item, and whether a choice made now was not applied. */
  notice?: string;
  evidence_choice_ignored?: boolean;
  datasets?: { id: number; name: string; status: string; withdrawn: number; record_count: number }[];
}

/** An importer this workbench has (GET /api/importers), whether it recognises a file or not. */
export interface ImporterInfo {
  name: string;
  label: string;
  version: string;
  extensions: string[];
}

export interface TimestampOptions {
  timezone: string;
  date_order: "auto" | "MDY" | "DMY";
  epoch:
    | "auto"
    | "seconds"
    | "milliseconds"
    | "microseconds"
    | "nanoseconds"
    | "webkit"
    | "cocoa"
    | "filetime"
    | "none";
}

export interface Mapping {
  artifact_type: string;
  artifact_type_field: string | null;
  timestamp_field: string | null;
  extra_timestamp_fields: string[];
  title_field: string | null;
  actor_field: string | null;
  recipients_field: string | null;
  original_id_field: string | null;
  original_path_field: string | null;
  exclude_from_text: string[];
  timestamps: TimestampOptions;
}

export type TsStatus =
  | "explicit_offset"
  | "assumed_tz"
  | "unknown_tz"
  | "ambiguous"
  | "unparsed"
  | "absent";

export interface PreviewRecord {
  locator: string;
  fields: Record<string, string>;
  normalised: {
    artifact_type: string;
    title: string | null;
    actor: string | null;
    recipients: string | null;
    original_id: string | null;
    original_path: string | null;
    ts_utc: string | null;
    ts_original: string | null;
    ts_status: TsStatus;
    ts_tz: string | null;
    ts_precision: string | null;
  };
  warnings: string[];
  injection_flags: string[];
}

export interface PreviewResult {
  source: SourceFile;
  importer: { name: string; label: string; version: string };
  candidates: { name: string; label: string; confidence: number; format: string }[];
  options: Record<string, unknown>;
  choices: Record<string, unknown[]>;
  fields: string[];
  records: PreviewRecord[];
  suggested_mapping: Mapping;
  mapping: Mapping;
  mapping_missing_fields: string[];
  notes: string[];
}

export interface Dataset {
  id: number;
  source_file_id: number;
  evidence_item_id: number | null;
  name: string;
  importer: string;
  importer_version: string;
  source_tool: string;
  source_tool_version: string;
  status: string;
  withdrawn: boolean;
  withdrawn_reason: string;
  record_count: number;
  warning_count: number;
  duplicate_count: number;
  created_at: string;
  completed_at: string | null;
  original_filename: string;
  source_sha256: string;
  size_bytes: number;
  evidence_number: string | null;
}

export interface Job {
  id: number;
  kind: string;
  status: string;
  progress_current: number;
  progress_total: number;
  message: string;
  error: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  active: boolean;
  params: Record<string, unknown>;
  checkpoint?: Record<string, unknown>;
}

export interface MetadataCondition {
  field: string;
  op: "eq" | "contains" | "exists";
  value: string;
}

export interface Scope {
  dataset_ids?: number[];
  evidence_item_ids?: number[];
  artifact_types?: string[];
  date_from?: string | null;
  date_to?: string | null;
  include_undated?: boolean;
  flagged_only?: boolean;
  bookmarked_only?: boolean;
  exclude_duplicates?: boolean;
  include_withdrawn?: boolean;
  metadata?: MetadataCondition[];
}

export interface ArtifactSummary {
  id: number;
  ref: string;
  dataset_id: number;
  evidence_item_id: number | null;
  source_locator: string;
  artifact_type: string;
  original_id: string | null;
  original_path: string | null;
  title: string | null;
  actor: string | null;
  recipients: string | null;
  ts_utc: string | null;
  ts_original: string | null;
  ts_status: TsStatus;
  ts_tz: string | null;
  ts_precision: string | null;
  duplicate_of: number | null;
  injection_flags: string[];
  has_warnings: boolean;
  preview?: string;
}

export interface TimelineEvent {
  role: string;
  source_field: string;
  /** The value exactly as it appears in the source. */
  original: string;
  utc: string;
  status: "explicit_offset" | "assumed_tz" | "unknown_tz";
  tz: string | null;
  precision: string | null;
  /** Empty when the position is certain to the second. */
  uncertainty: string;
  /** False for a value placed outside the selected period that could lie inside it. */
  in_period: boolean;
}

export interface TimelineItem extends ArtifactSummary {
  event: TimelineEvent;
}

export interface UnplacedItem extends ArtifactSummary {
  unplaced: { source_field: string; role: string; original: string | null; status: TsStatus; reason: string };
}

export interface TimelineBucket {
  key: string;
  count: number;
  start: string;
  end: string;
}

export interface TimelineSummary {
  records_in_scope: number;
  events: number;
  records_with_events: number;
  first_utc: string | null;
  last_utc: string | null;
  by_status: Record<string, number>;
  date_only: number;
  possibly_in_period: number;
  unplaced_values: Record<string, number>;
  unplaced_values_total: number;
  records_without_timestamp: number;
  fields: { source_field: string; primary: number; other: number }[];
  histogram: { unit: "hour" | "day" | "month" | "year"; requested: string; sparse: boolean; buckets: TimelineBucket[] } | null;
  coverage: { statement: string };
}

export interface ArtifactTimestamp {
  role: string;
  source_field: string;
  original: string;
  utc: string | null;
  status: TsStatus;
  tz: string | null;
  precision: string | null;
}

export interface ArtifactDetail extends ArtifactSummary {
  original: unknown;
  original_json: string;
  search_text: string;
  record_sha256: string;
  parse_warnings: string[];
  timestamps: ArtifactTimestamp[];
  dataset: {
    id: number;
    name: string;
    importer: string;
    importer_version: string;
    source_tool: string;
    source_tool_version: string;
    status: string;
    withdrawn: boolean;
  };
  source_file: {
    id: number;
    original_filename: string;
    original_path: string | null;
    stored_path: string | null;
    size_bytes: number;
    sha256: string;
    detected_format: string;
    detected_encoding: string;
  };
  evidence_item: { id: number; evidence_number: string; description: string } | null;
  /** The first of them; same_content_total is how many there are. */
  same_content: number[];
  same_content_total: number;
  translations?: { field: string; target_language: string; origin: "model" | "examiner"; status: "active" | "withdrawn"; version: number }[];
}

export interface Facets {
  artifact_types: { value: string; count: number }[];
  timestamp_statuses: { value: string; count: number }[];
  datasets: {
    id: number;
    name: string;
    status: string;
    withdrawn: number;
    record_count: number;
    evidence_item_id: number | null;
  }[];
  evidence_items: { id: number; evidence_number: string; description: string }[];
  totals: { artifacts: number; with_timestamp: number; flagged: number; duplicates: number };
  date_range: { min: string | null; max: string | null };
}

export type SearchMode = "fulltext" | "keyword" | "regex" | "semantic" | "hybrid";

export interface SearchRequest {
  query: string;
  mode: SearchMode;
  syntax?: "plain" | "fts5";
  case_sensitive?: boolean;
  scope: Scope;
  limit?: number;
  offset?: number;
  after_id?: number;
}

export interface SearchHit extends ArtifactSummary {
  snippet: string;
  score: number | null;
  matched_by: string[];
}

export interface SearchResult {
  mode: SearchMode;
  query: string;
  hits: SearchHit[];
  total: number | null;
  warnings: string[];
  coverage: { scope_artifacts: number; statement: string; [key: string]: unknown };
  interpreted_query?: string;
  next_offset?: number;
  next_after_id?: number;
}

export interface IndexStatus {
  total_chunks: number;
  /** Passages of withdrawn datasets without an embedding: they are not given to the model. */
  withdrawn_chunks?: number;
  embedded_chunks: number;
  embedding_model: string;
  detail: string;
  /** Passages longer than the embedding model accepts, embedded from their beginning only. */
  shortened_chunks: number;
  /** False when the endpoint type cannot say whether it shortened a passage. */
  shortening_reported: boolean;
  /** Why it is not known whether passages were shortened; empty when it is known. */
  shortening_unknown?: string;
  active_index: { id: number; model: string; model_digest: string; dimensions: number; row_count: number } | null;
}

export type SegmentStatus = "cited" | "uncited" | "invalid_citation" | "quote_not_found" | "structure";

export interface Segment {
  start: number;
  end: number;
  text: string;
  status: SegmentStatus;
  labels: string[];
  invalid_labels: string[];
  unverified_quotes: string[];
}

export interface Validation {
  segments: Segment[];
  used_labels: Record<string, number>;
  invalid_labels: Record<string, number>;
  unused_labels: string[];
  summary: {
    cited: number;
    uncited: number;
    invalid_citation: number;
    quote_not_found: number;
    statements: number;
    supported: number;
    unsupported: number;
    quotes_too_short_to_check?: number;
  };
  method: string;
}

export interface ChatRequest {
  question: string;
  scope: Scope;
  conversation_id?: number | null;
  retrieval?: "hybrid" | "fulltext" | "semantic";
  top_k?: number | null;
  pinned_artifact_ids?: number[];
}

export interface RunEventSource {
  label: string;
  rank: number;
  artifact: ArtifactSummary;
  chunk_id: number | null;
  char_start: number;
  char_end: number;
  passage_text: string;
  scores: Record<string, number>;
  injection_flags: string[];
}

export interface RunEvent {
  run_uuid: string;
  conversation_id: number;
  model: string;
  model_digest: string;
  sources: RunEventSource[];
  coverage_statement: string;
  warnings: string[];
}

export interface FinalEvent {
  /** null when the answer could not be stored (code "run_not_recorded"). */
  run_id: number | null;
  run_uuid: string;
  status: "completed" | "cancelled" | "failed";
  error: string;
  /** "", or why this is not an ordinary end: "run_not_recorded", "account_disabled". */
  code: string;
  response_text: string;
  validation: Validation;
  stats: Record<string, unknown>;
  warnings: string[];
  audit_seq: number | null;
  conversation_id: number;
}

export type ReviewStatus = "unreviewed" | "confirmed" | "rejected" | "needs_followup";

export interface Review {
  status: ReviewStatus;
  note: string;
  reviewer_name: string;
  reviewer_id: string;
  reviewed_at: string | null;
}

export interface RunListItem {
  id: number;
  run_uuid: string;
  conversation_id: number | null;
  status: string;
  started_at: string;
  finished_at: string;
  model: string;
  model_digest: string;
  question: string;
  error: string;
  review: Review;
}

export interface RunSource {
  label: string;
  artifact_id: number;
  ref: string;
  chunk_id: number | null;
  char_start: number;
  char_end: number;
  rank: number;
  passage_text: string;
  passage_sha256: string;
  artifact_type: string;
  title: string | null;
  ts_utc: string | null;
  ts_status: TsStatus;
  injection_flags: string[];
  scores: Record<string, number>;
}

export interface RunDetail {
  /** Cautions recorded with the run (present for runs recorded by 0.1.0 and later). */
  warnings?: string[];
  id: number;
  run_uuid: string;
  conversation_id: number | null;
  status: "completed" | "cancelled" | "failed";
  examiner_name: string;
  started_at: string;
  finished_at: string;
  provider: string;
  endpoint: string;
  model: string;
  model_digest: string;
  prompt_template: string;
  prompt_template_version: string;
  question: string;
  response_text: string;
  thinking_text: string;
  error: string;
  audit_seq: number;
  record_sha256: string;
  software_version: string;
  retrieval: { coverage_statement?: string; passages_dropped_for_context?: number; [k: string]: unknown };
  validation: Validation;
  response_stats: Record<string, unknown>;
  sources: RunSource[];
  review: Review;
}

export interface Conversation {
  id: number;
  title: string;
  created_at: string;
  runs: number;
  last_run_at: string | null;
}

export interface AuditEntry {
  seq: number;
  ts: string;
  actor_name: string;
  actor_id: string;
  action: string;
  object_type: string;
  object_id: string;
  payload_size?: number;
  payload_json: string | null;
  software_version: string;
  prev_hash: string;
  entry_hash: string;
}

// ---- the examiner's own records ----------------------------------------------------------

export type AnnotationKind = "bookmark" | "note" | "finding";
export type AnnotationStatus = "active" | "removed" | "draft" | "confirmed" | "withdrawn";

export interface AnnotationLink {
  type: "artifact" | "ai_run";
  id: number;
  quote: string;
  /** Present on the current version of an item; null when the target no longer exists. */
  target?: {
    id: number;
    artifact_type?: string;
    title?: string | null;
    actor?: string | null;
    ts_utc?: string | null;
    ts_status?: TsStatus;
    kind?: string;
    status?: string;
    question?: string;
    model?: string;
    started_at?: string;
    conversation_id?: number | null;
  } | null;
}

export interface Annotation {
  id: number;
  item_uuid: string;
  version: number;
  kind: AnnotationKind;
  status: AnnotationStatus;
  title: string;
  body: string;
  tags: string[];
  links: AnnotationLink[];
  origin: "examiner" | "ai_assisted";
  reason: string;
  created_at: string;
  created_by_name: string;
  created_by_id: string;
  content_sha256: string;
  first_created_at?: string;
}

export interface AnnotationDetail {
  item: Annotation;
  history: Annotation[];
}

export interface AnnotationList {
  items: Annotation[];
  next_before_id: number | null;
}

export interface AnnotationSummary {
  counts: Record<AnnotationKind, Record<string, number>>;
  tags: { tag: string; n: number }[];
}

export interface EntityGroupRef {
  item_uuid: string;
  name: string;
  category: string;
}

export interface EntityCoverage {
  records_in_scope: number;
  records_examined: number;
  records_not_examined: number;
  extractor_version: string;
  stale: boolean;
  capped_records: number;
  statement: string;
  model_records: number;
  model_records_in_part: number;
  names_statement: string;
}

export interface EntityRow {
  id: number;
  kind: string;
  kind_label: string;
  value: string;
  mentions: number;
  records: number;
  /** Where the mentions in scope come from. */
  source: "pattern" | "model" | "both";
  /** True for kinds only a model suggests (names): never observed by a pattern. */
  inferred: boolean;
  groups: EntityGroupRef[];
}

export interface EntityList {
  items: EntityRow[];
  total: number;
  next_offset: number | null;
  by_kind: Record<string, number>;
  coverage: EntityCoverage;
}

export interface EntityStatus {
  entities: number;
  mentions: number;
  stored_version: string | null;
  updated_at: string | null;
  kinds: { kind: string; label: string; inferred: boolean }[];
  coverage: EntityCoverage;
}

export interface EntityDetail {
  entity: { id: number; kind: string; kind_label: string; value: string; inferred: boolean };
  mentions: number;
  records: number;
  first_utc: string | null;
  last_utc: string | null;
  records_without_time: number;
  datasets: { id: number; name: string; records: number }[];
  spellings: { raw: string; mentions: number }[];
  spellings_total: number;
  found_together: { id: number; kind: string; kind_label: string; value: string; shared_records: number }[];
  found_together_limited: boolean;
  groups: EntityGroupRef[];
  coverage: EntityCoverage;
}

export interface EntityMention extends ArtifactSummary {
  mention: {
    mention_id: number;
    raw: string;
    source: "pattern" | "model";
    ai_run_id: number | null;
    char_start: number;
    char_end: number;
    before: string;
    after: string;
    text: string;
  };
}

export interface IdentityMember {
  kind: string;
  value: string;
  entity_id?: number | null;
  records?: number;
}

export interface IdentityGroup {
  id: number;
  item_uuid: string;
  version: number;
  status: "active" | "removed";
  name: string;
  category: string;
  note: string;
  members: IdentityMember[];
  reason: string;
  created_at: string;
  created_by_name: string;
  content_sha256: string;
  records_any_member?: number;
}

export interface IdentityView {
  item: IdentityGroup;
  history: IdentityGroup[];
}

// ---- Communications ---------------------------------------------------------------------

export interface CommProfile {
  dataset_id: number;
  version: number;
  status: "active" | "removed";
  sender_field: string;
  recipients_field: string;
  recipients_separator: string;
  thread_field: string;
  body_field: string;
  attachment_field: string;
  reason: string;
  created_at: string;
  created_by_name: string;
}

export interface CommDatasetStatus {
  dataset_id: number;
  name: string;
  withdrawn: boolean;
  records: number;
  profile: CommProfile | null;
  built: "no_profile" | "to_clear" | "current" | "stale" | "not_built" | "incomplete";
  messages: number;
  threads: number;
  without_thread: number;
  cut_values: number;
  unreadable: number;
}

export interface CommStatus {
  datasets: CommDatasetStatus[];
  deriver_version: string;
  needs_build: boolean;
}

export interface CommDatasetFields {
  dataset_id: number;
  name: string;
  sampled: number;
  fields: { name: string; records: number; example: string }[];
  suggestion: Record<string, string>;
  profile: CommProfile | null;
  history: CommProfile[];
}

export interface CommCoverage {
  records_in_scope: number;
  messages: number;
  in_conversations: number;
  not_in_a_conversation: number;
  datasets_without_profile: { dataset_id: number; name: string; records: number }[];
  not_built: number;
  statement: string;
}

export type CommBasis = "thread_field" | "participants";

export interface CommThreadRow {
  id: number;
  dataset_id: number;
  dataset: string;
  basis: CommBasis;
  basis_label: string;
  label: string;
  messages: number;
  messages_total: number;
  undated: number;
  first_utc: string | null;
  last_utc: string | null;
  attachments: number;
  participants: string[];
  participant_count: number;
}

export interface CommThreadList {
  items: CommThreadRow[];
  total: number;
  next_offset: number | null;
  coverage: CommCoverage;
}

export interface CommRef {
  label: string;
  artifact_id: number;
  position: number | null;
}

export interface CommStatement {
  text: string;
  labels: string[];
  status: "referenced" | "unreferenced" | "quote_not_found";
  unverified_quotes?: string[];
  refs: CommRef[];
}

export interface CommTopic {
  topic: string;
  labels: string[];
  status: "referenced" | "unreferenced";
  refs: CommRef[];
}

export interface CommSummary {
  run_id: number;
  status: "completed" | "cancelled" | "failed";
  started_at: string;
  finished_at: string;
  model: string;
  examiner_name: string;
  template_version: string;
  error: string;
  first_position: number | null;
  last_position: number | null;
  total_dated: number | null;
  coverage_statement: string;
  unusable: string;
  statements: CommStatement[];
  topics: CommTopic[];
  dropped: Record<string, number>;
  summary: Record<string, number>;
  method: string;
  warnings: string[];
  review: Review;
}

export interface DocumentDataset {
  dataset_id: number;
  name: string;
  importer: string;
  import_status: string;
  withdrawn: boolean;
  evidence_number: string | null;
  records: number;
  summaries: number;
  contradiction_lists: number;
  without_result: number;
}

export interface DocumentRef {
  label: string;
  artifact_id: number;
  dataset_id: number;
  dataset_name: string;
  locator: string;
  position: number | null;
}

export interface DocumentSide {
  label: string;
  given_label: string;
  quote: string;
  quote_status: string;
  ref: DocumentRef | null;
}

export interface DocumentStatement {
  text: string;
  status: string;
  cut: boolean;
  labels: string[];
  unknown_labels: string[];
  unverified_quotes: string[];
  quotes_too_short: number;
  quotes_without_record: number;
  marks_without_partner: number;
  refs: DocumentRef[];
}

export interface DocumentResult {
  run_id: number;
  kind: string;
  status: "completed" | "cancelled" | "failed";
  started_at: string;
  finished_at: string;
  model: string;
  examiner_name: string;
  template_version: string;
  error: string;
  parts: { dataset_id: number; dataset_name: string; import_status: string; total: number; first_position: number; last_position: number; records: number }[];
  records: number;
  flagged: string[];
  coverage_statement: string;
  unusable: string;
  statements: DocumentStatement[];
  items: { about: string; status: string; cut: boolean; first: DocumentSide; second: DocumentSide }[];
  dropped: Record<string, number>;
  summary: Record<string, number>;
  method: string;
  warnings: string[];
  withdrawn_datasets: string[];
  review: Review;
}

export interface DocumentResults {
  items: DocumentResult[];
  total: number;
  statement: string;
}

export interface CommThread {
  id: number;
  dataset_id: number;
  dataset: string;
  withdrawn: boolean;
  basis: CommBasis;
  basis_label: string;
  label: string;
  messages: number;
  dated: number;
  undated: number;
  first_utc: string | null;
  last_utc: string | null;
  attachments: number;
  zone_unknown: number;
  participants: { name: string; sent: number; received: number }[];
  participants_total: number;
  profile: CommProfile | null;
  statement: string;
  stale: boolean;
  summaries: CommSummary[];
  summaries_total: number;
}

export interface CommMessage {
  position: number;
  artifact_id: number;
  ts_utc: string | null;
  ts_original: string | null;
  ts_status: TsStatus;
  ts_precision: string | null;
  artifact_type: string;
  source_locator: string;
  duplicate_of: number | null;
  injection_flags: string[];
  sender: string;
  recipients: string[];
  text: string;
  text_truncated: boolean;
  text_from: "field" | "record";
  attachment: string;
  has_attachment: boolean;
}

export interface CommMessagePage {
  thread_id: number;
  undated: boolean;
  items: CommMessage[];
  next_position: number | null;
  body_field: string;
}

// ---- Triage -----------------------------------------------------------------------------

export type TriagePriority = "high" | "medium" | "low" | "not_assessed";
export type TriageDecision = "relevant" | "not_relevant" | "follow_up" | "undecided";

export interface TriageCounts {
  in_scope: number;
  high: number;
  medium: number;
  low: number;
  not_assessed: number;
  in_part: number;
  quote_not_found: number;
  flagged: number;
  undecided: number;
  relevant: number;
  not_relevant: number;
  follow_up: number;
  earlier_wording: number;
}

export interface TriageCriterion {
  item_uuid: string;
  version: number;
  status: "active" | "removed";
  name: string;
  description: string;
  wording_sha256: string;
  reason: string;
  created_at: string;
  created_by_name: string;
  counts?: TriageCounts;
}

export interface TriageItem {
  artifact_id: number;
  artifact_type: string;
  title: string | null;
  ts_utc: string | null;
  ts_status: TsStatus;
  dataset: string;
  withdrawn: boolean;
  duplicate_of: number | null;
  snippet: string;
  snippet_truncated: boolean;
  injection_flags: string[];
  /** Instruction-like text in what a model is given of it: its text or its header line. */
  flagged: boolean;
  flagged_in_header: boolean;
  priority: TriagePriority;
  listed_first_because_flagged: boolean;
  reason: string;
  quote: string;
  quote_status: "found" | "not_found" | "none";
  ai_run_id: number | null;
  in_part: boolean;
  decision: TriageDecision;
  decision_note: string;
  decision_version: number;
  decision_by: string;
  decision_at: string | null;
  decision_criteria_version: number | null;
}

export interface TriageQueue {
  criterion: TriageCriterion;
  items: TriageItem[];
  total: number;
  next_offset: number | null;
  counts: TriageCounts;
  coverage_statement: string;
  order: string;
}

export interface TriageDecisionVersion {
  version: number;
  decision: TriageDecision;
  note: string;
  criteria_version: number;
  created_at: string;
  created_by_name: string;
}

export interface TriageRecord {
  criterion: TriageCriterion;
  item: TriageItem;
  earlier_ratings: {
    priority: "high" | "medium" | "low";
    reason: string;
    quote: string;
    quote_status: string;
    ai_run_id: number;
    criteria_version: number | null;
  }[];
  decisions: TriageDecisionVersion[];
}

// --- translation --------------------------------------------------------------------

export type TranslationState = "none" | "model" | "examiner" | "withdrawn";

export interface ScriptDetection {
  detector_version: string;
  in_scope: number;
  examined: number;
  complete: boolean;
  scripts: { script: string; records: number; letters: number }[];
  no_letters: number;
  statement: string;
}

export interface TranslationSet {
  dataset_id: number;
  dataset: string;
  field: string;
  target_language: string;
  model: number;
  examiner: number;
  withdrawn: number;
}

export interface TranslationOverview {
  detection: ScriptDetection;
  sets: TranslationSet[];
}

export interface TranslationFields {
  dataset_id: number;
  name: string;
  sampled: number;
  fields: { name: string; records: number; example: string }[];
}

export interface TranslationCounts {
  in_scope: number;
  none: number;
  model: number;
  examiner: number;
  withdrawn: number;
  numbers_differ: number;
  in_part: number;
}

export interface TranslationItem {
  artifact_id: number;
  artifact_type: string;
  title: string | null;
  ts_utc: string | null;
  ts_status: string;
  dataset: string;
  withdrawn: boolean;
  injection_flags: string[];
  has_field: boolean;
  source: string;
  source_chars: number;
  scripts: string[];
  state: TranslationState;
  translation: string;
  version: number;
  source_language: string;
  numbers_differ: boolean;
  in_part: boolean;
  unchanged: boolean;
  by: string;
  at: string | null;
  ai_run_id: number | null;
}

export interface TranslationQueue {
  items: TranslationItem[];
  total: number;
  next_offset: number | null;
  counts: TranslationCounts;
  coverage_statement: string;
  target_language: string;
  not_examined: number;
  /** What the choice of writing systems leaves out, in words; empty when nothing. */
  choice_statement: string;
  order: string;
}

export interface TranslationChecks {
  numbers_missing: string[];
  numbers_added: string[];
  numbers_differ: boolean;
  unchanged: boolean;
  in_part: boolean;
}

export interface TranslationVersion {
  id: number;
  version: number;
  origin: "model" | "examiner";
  status: "active" | "withdrawn";
  text: string;
  source_chars: number;
  chars_given: number;
  source_language: string;
  provider: string;
  ai_run_id: number | null;
  run_uuid: string | null;
  model: string;
  checks: TranslationChecks;
  note: string;
  created_at: string;
  created_by_name: string;
}

export interface TranslationRecord {
  artifact_id: number;
  dataset_id: number;
  injection_flags: string[];
  fields: { name: string; chars: number }[];
  existing: { field: string; target_language: string; state: TranslationState; version: number }[];
  field?: string;
  target_language?: string;
  source?: string;
  source_chars?: number;
  detection?: {
    letters: number;
    scripts: { script: string; letters: number }[];
    language: string;
    language_basis: string;
  };
  current?: TranslationVersion | null;
  history?: TranslationVersion[];
}

export interface TranslationExport {
  file_name: string;
  download_url: string;
  directory: string;
  sha256: string;
  size_bytes: number;
  records: number;
  by_model: number;
  by_examiner: number;
  capped: boolean;
  coverage_statement: string;
}

// --- Reports --------------------------------------------------------------------------

export interface ReportMeta {
  id: number;
  report_uuid: string;
  title: string;
  content_sha256: string;
  created_at: string;
  created_by_name: string;
  created_by_id: string;
}

/** The newest stored reports, and how many the case holds. */
export interface ReportList {
  reports: ReportMeta[];
  total: number;
}

export interface ReportOutline {
  findings: number;
  drafts: number;
  notes: number;
  references: number;
  findings_without_a_record: number;
  remarks: string[];
}

/** One finding, draft or note as the server laid it out; every value is plain text. */
export interface ReportItemBlock {
  type: "item";
  label: string;
  draft: boolean;
  ai_assisted: boolean;
  title: string;
  body: string;
  meta: string;
  /** Per reference: lines of [name, value]. */
  references: [string, string][][];
}

export type ReportBlock =
  | { type: "p" | "label"; text: string }
  | { type: "kv"; rows: [string, string][] }
  | { type: "table"; header: string[]; rows: string[][] }
  | ReportItemBlock;

export interface ReportSection {
  heading: string;
  blocks: ReportBlock[];
}

export interface ReportView {
  report?: ReportMeta;
  outline: ReportOutline;
  sections: ReportSection[];
}

export type ReportFormat = "html" | "docx" | "csv" | "json";

export interface ReportFile {
  file_name: string;
  format: ReportFormat;
  size_bytes: number;
  sha256: string;
  report_uuid: string;
  download_url: string;
  directory: string;
}

export interface ReportRequest {
  title: string;
  scope_statement: string;
  methodology_statement: string;
  limitations_statement: string;
  finding_uuids: string[] | null;
  include_drafts: boolean;
  include_notes: boolean;
  note_tag: string;
  verify: boolean;
}

// --- Correlation across evidence items or datasets ------------------------------------

export type Across = "evidence_item" | "dataset";

export interface SharedIdentifier {
  id: number;
  kind: string;
  kind_label: string;
  value: string;
  source: "pattern" | "model" | "both";
  inferred: boolean;
  /** In how many items (or datasets) with records in scope. */
  units: number;
  records: number;
  /** Of those records, how many are flagged as copies of another one of them. */
  duplicates: number;
  in_every_unit: boolean;
  found_in: { id: number; name: string; records: number; first_utc: string | null; last_utc: string | null }[];
  groups: EntityGroupRef[];
}

export interface SharedIdentifiers {
  items: SharedIdentifier[];
  total: number;
  next_offset: number | null;
  across: Across;
  units: { id: number; name: string; records_in_scope: number }[];
  records_left_out: number;
  /** Every filter that was applied, in words; the statement names them too. */
  filters: string[];
  /** Of all identifiers (not of the page): with copies among their records, with nothing but copies. */
  with_duplicates: number;
  only_duplicates: number;
  statement: string;
  coverage: EntityCoverage;
}

export interface NearValue {
  source_field: string;
  role: string;
  original: string;
  utc: string | null;
  status: string;
  tz: string | null;
  precision: string | null;
  uncertainty: string;
}

export interface NearItem extends ArtifactSummary {
  event: NearValue & { utc: string; seconds_from_anchor: number };
  unit: { id: number; name: string };
  /** The same stored content as the record asked about, whichever of the two carries the flag. */
  copy_of_record: boolean;
}

export interface NearInTimeResult {
  anchor: NearValue | null;
  values: NearValue[];
  across: Across;
  window_seconds: number;
  items: NearItem[];
  total: number;
  by_unit: { id: number; name: string; values: number }[];
  same_unit: number;
  possible_outside: number;
  /** Of those, how many only because the time compared with is itself uncertain. */
  possible_by_anchor: number;
  uncertain_listed: number;
  /** Records in the window that are copies of another one there or of the record asked about. */
  duplicate_records: number;
  duplicates_of_record: number;
  statement: string;
}

/** One time a model was asked about a picture. `text` is a model's and only set when usable. */
export interface PictureDescription {
  run_id: number;
  status: string;
  usable: boolean;
  text: string;
  model: string;
  model_digest: string;
  finished_at: string;
  error: string;
  unusable: string;
  instruction_like: string[];
  warnings: string[];
  review: Review;
}

export interface PictureItem {
  artifact_id: number;
  ref: string;
  dataset_id: number;
  source_locator: string;
  ts_utc: string | null;
  ts_status: TsStatus;
  file_name: string;
  format: string | null;
  width: number | null;
  height: number | null;
  bytes: number | null;
  sha256: string | null;
  flagged: boolean;
  /** Why the page does not show this picture / why it is not given to a model; empty: it is. */
  not_shown: string;
  not_given: string;
  description: PictureDescription | null;
}

export interface PictureList {
  items: PictureItem[];
  next_after_id: number | null;
  total: number;
  with_description: number;
  matching: number;
  coverage_statement: string;
}

export interface PictureRecord {
  artifact_id: number;
  format: string;
  width: number | null;
  height: number | null;
  bytes: number | null;
  sha256: string;
  frames: number;
  not_shown: string;
  not_given: string;
  descriptions: PictureDescription[];
}

// ---- accounts (only where they are switched on in the start-up configuration) ----------

export type AccountRole = "administrator" | "examiner";

export interface SignedIn {
  id: number;
  username: string;
  examiner_name: string;
  examiner_id: string;
  organization: string;
  role: AccountRole;
}

export interface SessionInfo {
  accounts: boolean;
  signed_in: boolean;
  account: SignedIn | null;
  must_change_password: boolean;
  /** "here": the first account can be made in this browser; "elsewhere": only on the
   * server machine; false: accounts exist. */
  first_account: "here" | "elsewhere" | false;
  encrypted: boolean;
  idle_minutes?: number;
}

export interface Account extends SignedIn {
  disabled: boolean;
  must_change_password: boolean;
  created_at: string;
  created_by: string;
  updated_at: string;
}
