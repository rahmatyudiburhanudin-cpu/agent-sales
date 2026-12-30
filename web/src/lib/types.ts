// Bentuk data dari api /v1/* (backend/app/api/dashboard.py, auth.py).
import type { User } from "./session";

export type Me = User & { pending_approvals: number };

export type ApprovalStatus = "PENDING" | "APPROVED" | "REJECTED" | "REVISION" | "STALE" | "SUPERSEDED" | "EXPIRED";
export type SubjectType = "script" | "content" | "reply" | "template";

export type Page<T, K extends string = string> = { items: T[]; has_more: boolean; counts: Partial<Record<K, number>> };

export type ApprovalItem = {
  id: number;
  subject_type: SubjectType;
  subject_id: number;
  status: ApprovalStatus;
  preview: string;
  risk_flags: string[];
  edited_by_human: boolean;
  created_at: string;
  expires_at: string;
  decided_by: string | null;
  decided_via: string | null;
  decided_at: string | null;
};

export type LeadMessage = { direction: "in" | "out"; thread: "dm" | "comment"; text: string };

export type ApprovalDetail = {
  id: number;
  subject_type: SubjectType;
  subject_id: number;
  payload: { text?: string; action?: string; asset_keys?: string[]; hashtags?: string[]; [k: string]: unknown };
  hash_prefix: string;
  status: ApprovalStatus;
  expires_at: string;
  decided_by: string | null;
  decided_at: string | null;
  decided_via: string | null;
  risk_flags: string[];
  created_at: string;
  note: string | null;
  edited_by_human: boolean;
  supersedes_approval_id: number | null;
  video_estimate?: { seconds: number; est_cost_idr: number } | null;
  context?: {
    lead_id: number;
    username: string | null;
    intent: string | null;
    score: number | null;
    stage: string;
    messages: LeadMessage[];
  } | null;
};

export type LeadStage = "NEW" | "ENGAGED" | "QUALIFIED" | "NURTURING" | "WON" | "LOST";

export type LeadItem = {
  id: number;
  username: string | null;
  intent: string | null;
  score: number | null;
  stage: LeadStage;
  assigned_to: { id: number; name: string } | null;
  last_inbound_at: string | null;
  created_at: string;
  anonymized: boolean;
};

export type LeadDetail = LeadItem & { lead_id: number; messages: LeadMessage[]; won_at: string | null };

export type ContentItem = {
  id: number;
  format: "feed" | "carousel" | "reel";
  status: string;
  caption_preview: string;
  caption: string;
  hashtags: string[];
  images: number;
  scheduled_at: string | null;
  ig_media_id: string | null;
  created_at: string;
  brief_id: number | null;
  asset_keys: string[];
  media_kind: "none" | "image" | "video";
};

export type Assignable = { id: number; name: string; role: string };

export type Summary = {
  approvals: {
    pending: number;
    by_type: Partial<Record<SubjectType, number>>;
    next_expiry: string | null;
    urgent: { id: number; subject_type: SubjectType; preview: string; expires_at: string; risk_flags: string[] }[];
  };
  leads: { by_stage: Record<LeadStage, number>; qualified_unassigned: number };
  content: { by_status: Record<string, number>; published_30d: number };
  cost: {
    period: string;
    budgets: { scope: string; limit_idr: number; spent_idr: number; reserved_idr: number }[];
    month_total_idr: number;
    month_by_service: { key: string; calls: number; cost_idr: number }[];
  };
};
