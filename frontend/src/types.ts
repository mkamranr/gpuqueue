// What the dashboard uses of the API's responses. tests/api/test_dashboard.py compares these with
// the server's schemas, so keep one field per line. Fields may be left out, but not invented.

export type JobStatus =
  | "QUEUED"
  | "WAITING"
  | "SCHEDULED"
  | "STARTING"
  | "RUNNING"
  | "CANCELLING"
  | "RETRY_WAIT"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED"
  | "TIMED_OUT"
  | "INTERRUPTED";

export type LogStream = "stdout" | "stderr";

export interface Pagination {
  total: number;
  limit: number;
  offset: number;
}

export interface JobSummary {
  id: string;
  name: string | null;
  status: JobStatus;
  priority: string;
  progress_percent: number | null;
  progress_message: string | null;
  error_message: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  retry_at: string | null;
}

export interface JobListResponse {
  items: JobSummary[];
  pagination: Pagination;
}

export interface JobStatusResponse {
  id: string;
  status: JobStatus;
}

export interface AttemptResponse {
  id: string;
  attempt_number: number;
  gpu_uuid: string | null;
  pid: number | null;
  exit_code: number | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface ResourceRequest {
  gpu: string | number | (string | number)[];
  vram_gb: number | null;
  exclusive: boolean;
}

export interface ExecutionPolicy {
  timeout_seconds: number | null;
  retries: number;
}

export interface JobResponse extends JobSummary {
  command: string[];
  working_dir: string | null;
  resources: ResourceRequest;
  execution: ExecutionPolicy;
  environment_variables: string[];
  latest_attempt: AttemptResponse | null;
}

export interface EventResponse {
  sequence: number;
  event_type: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface EventListResponse {
  items: EventResponse[];
  pagination: Pagination;
}

export interface LogResponse {
  attempt: number;
  text: string;
  offset: number;
  next_offset: number;
  end_offset: number;
}

export interface GPUMetricsResponse {
  used_memory_mb: number | null;
  free_memory_mb: number | null;
  gpu_utilization_percent: number | null;
  temperature_celsius: number | null;
  power_watts: number | null;
}

export interface GPUTelemetryResponse {
  status: "ok" | "stale" | "unavailable";
  detail: string | null;
  metrics: GPUMetricsResponse | null;
}

export interface GPUReservationsResponse {
  count: number;
  declared_memory_mb: number;
  exclusive: boolean;
}

export interface GPUResponse {
  uuid: string;
  index: number;
  name: string;
  total_memory_mb: number;
  enabled: boolean;
  reservations: GPUReservationsResponse;
  telemetry: GPUTelemetryResponse;
}

export interface GPUListResponse {
  items: GPUResponse[];
}

export interface GPUHistorySample {
  sampled_at: string;
  used_memory_mb: number | null;
  gpu_utilization_percent: number | null;
}

export interface GPUHistory {
  uuid: string;
  samples: GPUHistorySample[];
}

export interface GPUHistoryResponse {
  sample_interval_seconds: number;
  items: GPUHistory[];
}

export interface AssignedJobResponse {
  job: JobSummary;
  gpu_uuid: string;
  reserved_memory_mb: number | null;
  exclusive: boolean;
}

export interface RejectionResponse {
  gpu: string;
  code: string;
  required_mb: number | null;
  available_mb: number | null;
  usable_mb: number | null;
}

export interface QueuedJobResponse {
  job: JobSummary;
  required_memory_mb: number | null;
  exclusive: boolean;
  priority_raised_by: number;
  reason: string | null;
  gpus: RejectionResponse[];
}

export interface QueueResponse {
  assigned: AssignedJobResponse[];
  waiting: QueuedJobResponse[];
  waiting_total: number;
  retrying: JobSummary[];
}

export interface JobLimits {
  gpu_safety_margin_gb: number;
}

export interface SystemInfoResponse {
  version: string;
  gpu_driver_version: string | null;
  job_limits: JobLimits;
}

export interface ComponentHealth {
  status: string;
  detail: string | null;
}

export interface HealthComponents {
  database: ComponentHealth;
  gpu_backend: ComponentHealth;
}

export interface HealthResponse {
  version: string;
  components: HealthComponents;
}

export interface DayStatistics {
  date: string;
  outcomes: Record<string, number>;
}

export interface DistributionResponse {
  count: number;
  median: number | null;
  p95: number | null;
}

export interface GPUUsage {
  uuid: string;
  job_seconds: number;
}

export interface StatisticsResponse {
  since: string;
  until: string;
  days: DayStatistics[];
  wait_seconds: DistributionResponse;
  run_seconds: DistributionResponse;
  gpus: GPUUsage[];
}
