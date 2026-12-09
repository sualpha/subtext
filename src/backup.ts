import { invoke } from '@tauri-apps/api/core'

export interface WorkspaceCounts {
  documents: number
  studies: number
  annotations: number
  bookmarks: number
  sessions: number
  turns: number
}

export interface WorkspaceBackupStatus {
  db_exists: boolean
  size_bytes: number
  counts: WorkspaceCounts
}

export interface WorkspaceBackupManifest {
  format_version: number
  app_version: string
  created_at: string
  source_platform: string
  credentials_excluded: boolean
  library_sha256: string
  library_bytes: number
  counts: WorkspaceCounts
}

export interface WorkspaceBackupResult {
  filename: string
  archive_bytes: number
  manifest: WorkspaceBackupManifest
}

export interface WorkspaceBackupInspection {
  preview_id: number
  filename: string
  archive_sha256: string
  format_version: number
  app_version: string
  created_at: string
  source_platform: string
  credentials_excluded: boolean
  backup_counts: WorkspaceCounts
  current_counts: WorkspaceCounts
  backup_documents: {
    document_id: string
    title: string
    filename: string
    text_hash: string
    char_count: number
  }[]
  comparison: {
    shared_documents: number
    only_in_backup: number
    only_in_current: number
    hash_conflicts: number
  }
}

export interface WorkspaceRestoreResult {
  restored: boolean
  counts: WorkspaceCounts
}

export const workspaceBackupStatus = () =>
  invoke<WorkspaceBackupStatus>('workspace_backup_status')

export const createWorkspaceBackup = () =>
  invoke<WorkspaceBackupResult | null>('create_workspace_backup')

export const inspectWorkspaceBackup = () =>
  invoke<WorkspaceBackupInspection | null>('inspect_workspace_backup')

export const confirmWorkspaceRestore = (previewId: number) =>
  invoke<WorkspaceRestoreResult>('confirm_workspace_restore', { previewId })

export const discardWorkspaceRestore = (previewId: number) =>
  invoke<void>('discard_workspace_restore', { previewId })
