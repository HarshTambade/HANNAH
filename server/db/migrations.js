"use strict";

/**
 * Schema migrations, applied in order and recorded in hannah_migrations.
 * Statements use SQL that both Postgres and SQLite accept: TEXT ids, BIGINT
 * epoch milliseconds, JSON stored as TEXT. Never edit an applied migration;
 * add a new one.
 */
const MIGRATIONS = [
  {
    version: 1,
    name: "accounts, vault, keys, sync, spend, audit",
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_users (
        id TEXT PRIMARY KEY,
        email TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        display_name TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_sessions (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        created_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        last_seen_at BIGINT NOT NULL,
        user_agent TEXT
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_sessions_user ON hannah_sessions (user_id)",
      `CREATE TABLE IF NOT EXISTS hannah_credentials (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        provider_id TEXT NOT NULL,
        key_id TEXT NOT NULL,
        wrapped_key TEXT NOT NULL,
        ciphertext TEXT NOT NULL,
        hint TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, provider_id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_api_keys (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        prefix TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        last_used_at BIGINT,
        revoked_at BIGINT
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_api_keys_user ON hannah_api_keys (user_id)",
      `CREATE TABLE IF NOT EXISTS hannah_user_data (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        namespace TEXT NOT NULL,
        value TEXT NOT NULL,
        version INTEGER NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, namespace)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_spend (
        credential_id TEXT NOT NULL,
        day TEXT NOT NULL,
        usd DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (credential_id, day)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_audit (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        event TEXT NOT NULL,
        detail TEXT,
        created_at BIGINT NOT NULL
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_audit_user ON hannah_audit (user_id, created_at)",
      `CREATE TABLE IF NOT EXISTS hannah_sync_blobs (
        sync_id TEXT PRIMARY KEY,
        blob TEXT NOT NULL,
        version BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
      )`,
    ],
  },
  {
    version: 2,
    name: "webhooks",
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_webhooks (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        url TEXT NOT NULL,
        secret TEXT NOT NULL,
        events TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        last_status INTEGER,
        last_delivery_at BIGINT
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_webhooks_user ON hannah_webhooks (user_id)",
    ],
  },
  {
    version: 3,
    name: "tasks across devices",
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_device_tasks (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        device_id TEXT NOT NULL,
        device_name TEXT NOT NULL,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        detail TEXT,
        status TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        expires_at BIGINT,
        decided_at BIGINT,
        decided_by TEXT
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_device_tasks_user ON hannah_device_tasks (user_id, updated_at)",
    ],
  },
  {
    version: 4,
    name: "calendar and email connections",
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_connections (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        provider TEXT NOT NULL,
        account_email TEXT,
        scopes TEXT NOT NULL,
        key_id TEXT NOT NULL,
        wrapped_key TEXT NOT NULL,
        ciphertext TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, provider)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_oauth_states (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        provider TEXT NOT NULL,
        key_id TEXT NOT NULL,
        wrapped_key TEXT NOT NULL,
        ciphertext TEXT NOT NULL,
        return_to TEXT,
        expires_at BIGINT NOT NULL
      )`,
    ],
  },
  {
    version: 5,
    name: "durable task runs",
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_task_runs (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        status TEXT NOT NULL,
        record TEXT NOT NULL,
        version INTEGER NOT NULL,
        last_write_id TEXT,
        lease_device_id TEXT,
        lease_device_name TEXT,
        lease_expires_at BIGINT,
        last_device_name TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        finished_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_task_runs_user ON hannah_task_runs (user_id, updated_at)",
    ],
  },
  {
    version: 6,
    name: "workflow engine",
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_workflows (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        name TEXT NOT NULL,
        description TEXT,
        draft TEXT NOT NULL,
        draft_version INTEGER NOT NULL,
        published_version INTEGER,
        active INTEGER NOT NULL DEFAULT 0,
        approved_manifest TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_workflow_versions (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        workflow_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        definition TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, workflow_id, version)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_workflow_executions (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        workflow_id TEXT NOT NULL,
        workflow_version INTEGER,
        definition TEXT NOT NULL,
        mode TEXT NOT NULL,
        status TEXT NOT NULL,
        trigger_node_id TEXT NOT NULL,
        trigger_data TEXT,
        state TEXT,
        error TEXT,
        error_node TEXT,
        waiting TEXT,
        wait_until BIGINT,
        resume TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        idempotency_key TEXT,
        retry_of TEXT,
        cancel_requested INTEGER NOT NULL DEFAULT 0,
        lease_owner TEXT,
        lease_expires_at BIGINT,
        created_at BIGINT NOT NULL,
        started_at BIGINT,
        finished_at BIGINT,
        updated_at BIGINT NOT NULL
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_wf_exec_user ON hannah_workflow_executions (user_id, created_at)",
      "CREATE INDEX IF NOT EXISTS hannah_wf_exec_status ON hannah_workflow_executions (status, wait_until)",
      "CREATE UNIQUE INDEX IF NOT EXISTS hannah_wf_exec_idem ON hannah_workflow_executions (user_id, idempotency_key)",
      `CREATE TABLE IF NOT EXISTS hannah_workflow_node_runs (
        execution_id TEXT NOT NULL REFERENCES hannah_workflow_executions(id) ON DELETE CASCADE,
        node_id TEXT NOT NULL,
        node_name TEXT NOT NULL,
        status TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        started_at BIGINT,
        finished_at BIGINT,
        input TEXT,
        output TEXT,
        error TEXT,
        PRIMARY KEY (execution_id, node_id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_workflow_triggers (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        workflow_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        config TEXT NOT NULL,
        secret_hash TEXT,
        secret_key_id TEXT,
        secret_wrapped TEXT,
        secret_ciphertext TEXT,
        enabled INTEGER NOT NULL DEFAULT 0,
        next_run_at BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
      )`,
      "CREATE UNIQUE INDEX IF NOT EXISTS hannah_wf_trigger_node ON hannah_workflow_triggers (user_id, workflow_id, node_id)",
      "CREATE INDEX IF NOT EXISTS hannah_wf_trigger_due ON hannah_workflow_triggers (kind, enabled, next_run_at)",
      `CREATE TABLE IF NOT EXISTS hannah_workflow_deliveries (
        trigger_id TEXT NOT NULL,
        delivery_id TEXT NOT NULL,
        received_at BIGINT NOT NULL,
        PRIMARY KEY (trigger_id, delivery_id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_workflow_credentials (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        name TEXT NOT NULL,
        type TEXT NOT NULL,
        key_id TEXT NOT NULL,
        wrapped_key TEXT NOT NULL,
        ciphertext TEXT NOT NULL,
        hint TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_notifications (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        source TEXT,
        created_at BIGINT NOT NULL,
        read_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_notifications_user ON hannah_notifications (user_id, created_at)",
    ],
  },
  {
    version: 7,
    name: "workflow trigger state",
    // Polling triggers (new email) keep their cursor here: what they've already seen.
    statements: ["ALTER TABLE hannah_workflow_triggers ADD COLUMN state TEXT"],
  },
  {
    version: 8,
    name: "workflow desktop jobs",
    // A step that runs on the user's desktop app: the server queues it here, a
    // signed-in desktop app claims it, runs it (asking the user there) and
    // reports back, which resumes the waiting execution.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_workflow_device_jobs (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        workflow_id TEXT NOT NULL,
        execution_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        input TEXT NOT NULL,
        status TEXT NOT NULL,
        device_id TEXT,
        device_name TEXT,
        claimed_at BIGINT,
        result TEXT,
        error TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_workflow_device_jobs_user ON hannah_workflow_device_jobs (user_id, status, created_at)",
    ],
  },
  {
    version: 9,
    name: "phone bridge",
    // A phone paired to the account with its own key; one-time pairing codes;
    // and short-lived commands (call, SMS, contact lookup) a computer sends it.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_paired_phones (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        platform TEXT NOT NULL,
        public_key TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        capabilities TEXT NOT NULL,
        is_default INTEGER NOT NULL DEFAULT 0,
        paired_by TEXT,
        created_at BIGINT NOT NULL,
        last_seen_at BIGINT,
        revoked_at BIGINT
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_paired_phones_user ON hannah_paired_phones (user_id)",
      `CREATE TABLE IF NOT EXISTS hannah_phone_pairing_codes (
        code_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        created_by TEXT,
        created_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        used_at BIGINT,
        phone_id TEXT
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_phone_commands (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        phone_id TEXT NOT NULL,
        action TEXT NOT NULL,
        payload TEXT NOT NULL,
        nonce TEXT NOT NULL,
        status TEXT NOT NULL,
        requested_by TEXT,
        created_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        delivered_at BIGINT,
        finished_at BIGINT,
        result TEXT
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_phone_commands_phone ON hannah_phone_commands (phone_id, status, created_at)",
      "CREATE INDEX IF NOT EXISTS hannah_phone_commands_user ON hannah_phone_commands (user_id, created_at)",
    ],
  },
  {
    version: 10,
    name: "workflow pause and recovery count",
    // pause_requested: the person asked to pause a running execution; the worker
    // stops before the next step. recoveries: how many times a stalled run was put
    // back in the queue after its worker disappeared (attempts also counts normal
    // resumes after waits, so it can't be used for dead-lettering).
    statements: [
      "ALTER TABLE hannah_workflow_executions ADD COLUMN pause_requested INTEGER NOT NULL DEFAULT 0",
      "ALTER TABLE hannah_workflow_executions ADD COLUMN recoveries INTEGER NOT NULL DEFAULT 0",
    ],
  },
  {
    version: 11,
    name: "chat channels",
    // A chat app (Telegram) that reaches HANNAH for one account. The bot token is
    // sealed by the vault; the webhook secret and pairing code are kept as hashes.
    // Only the paired chat gets answers; history keeps the last few turns.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_channels (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        name TEXT NOT NULL,
        secret_key_id TEXT NOT NULL,
        secret_wrapped TEXT NOT NULL,
        secret_ciphertext TEXT NOT NULL,
        webhook_secret_hash TEXT NOT NULL,
        pairing_code_hash TEXT,
        pairing_expires_at BIGINT,
        paired_chat_id TEXT,
        paired_name TEXT,
        history TEXT,
        last_update_id BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_channels_user ON hannah_channels (user_id)",
    ],
  },
  {
    version: 12,
    name: "more chat channels",
    // Slack, Discord, Google Chat, Teams and WhatsApp (server/channel-drivers.js).
    // config: the platform's non-secret settings (app id, public key, phone number id …).
    // allowed: people the owner approved besides the paired chat; pending: who asked.
    // seen: recent event ids, so a platform's retries are answered once.
    statements: [
      "ALTER TABLE hannah_channels ADD COLUMN config TEXT",
      "ALTER TABLE hannah_channels ADD COLUMN allowed TEXT",
      "ALTER TABLE hannah_channels ADD COLUMN pending TEXT",
      "ALTER TABLE hannah_channels ADD COLUMN seen TEXT",
    ],
  },
  {
    version: 13,
    name: "phone requests from workflows",
    // A workflow step's phone request carries its execution and step, so the
    // phone's result resumes that run (and a retry doesn't send a second one).
    statements: [
      "ALTER TABLE hannah_phone_commands ADD COLUMN execution_id TEXT",
      "ALTER TABLE hannah_phone_commands ADD COLUMN node_id TEXT",
      "CREATE INDEX IF NOT EXISTS hannah_phone_commands_execution ON hannah_phone_commands (execution_id, node_id)",
    ],
  },
  {
    version: 14,
    name: "feedback and AI content reports in the database",
    // Serverless hosts have no writable disk, so reports kept only in a local
    // file were lost there. No account id, IP or chat text is stored.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_feedback (
        id TEXT PRIMARY KEY,
        category TEXT NOT NULL,
        message TEXT NOT NULL,
        app_version TEXT,
        platform TEXT,
        inference_mode TEXT,
        mode_detail TEXT,
        diagnostics TEXT,
        created_at BIGINT NOT NULL
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_feedback_created ON hannah_feedback (created_at)",
      `CREATE TABLE IF NOT EXISTS hannah_content_reports (
        id TEXT PRIMARY KEY,
        message_id TEXT NOT NULL,
        reason TEXT NOT NULL,
        app_version TEXT,
        platform TEXT,
        inference_mode TEXT,
        mode_detail TEXT,
        created_at BIGINT NOT NULL
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_content_reports_created ON hannah_content_reports (created_at)",
    ],
  },
  {
    version: 15,
    name: "shared rate limits",
    // On serverless hosts each instance has its own memory, so per-address
    // limits for public write routes are counted here instead (one row per
    // limit and address, reset when its window ends).
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_rate_limits (
        key TEXT PRIMARY KEY,
        count INTEGER NOT NULL,
        reset_at BIGINT NOT NULL
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_rate_limits_reset ON hannah_rate_limits (reset_at)",
    ],
  },
  {
    version: 16,
    name: "generated documents and research history",
    // Files HANNAH made for an account (kept so they can be downloaded again,
    // revised, and produced by scheduled workflows) and the research behind
    // them. Bytes are stored as base64 text, which every supported database
    // takes. Rows are per user; expires_at is null for files the person keeps.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_documents (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        family_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        name TEXT NOT NULL,
        format TEXT NOT NULL,
        mime TEXT NOT NULL,
        bytes INTEGER NOT NULL,
        content TEXT NOT NULL,
        spec TEXT,
        summary TEXT,
        source TEXT NOT NULL,
        request TEXT,
        created_at BIGINT NOT NULL,
        expires_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_documents_recent ON hannah_documents (user_id, created_at)",
      `CREATE TABLE IF NOT EXISTS hannah_research (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        question TEXT NOT NULL,
        mode TEXT NOT NULL,
        result TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_research_recent ON hannah_research (user_id, created_at)",
    ],
  },
  {
    version: 17,
    name: "action engine, permissions, integrations and coding tasks",
    // One record per meaningful action HANNAH takes or asks to take for an
    // account (the audit trail and the approval queue are the same rows), the
    // account's permission policy and standing grants, token-based
    // integrations (GitHub) sealed with the vault, connected repositories and
    // durable coding tasks. Every row is per user.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_actions (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        idempotency_key TEXT NOT NULL,
        action TEXT NOT NULL,
        service TEXT NOT NULL,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        executor TEXT NOT NULL,
        request TEXT,
        intent TEXT,
        agent TEXT,
        source TEXT,
        task_id TEXT,
        resource TEXT,
        account TEXT,
        params TEXT NOT NULL,
        preview TEXT,
        permission TEXT,
        approval TEXT,
        response TEXT,
        verification TEXT,
        error TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        executed_at BIGINT,
        expires_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE UNIQUE INDEX IF NOT EXISTS hannah_actions_once ON hannah_actions (user_id, idempotency_key)",
      "CREATE INDEX IF NOT EXISTS hannah_actions_recent ON hannah_actions (user_id, created_at)",
      "CREATE INDEX IF NOT EXISTS hannah_actions_waiting ON hannah_actions (user_id, status)",
      `CREATE TABLE IF NOT EXISTS hannah_permissions (
        user_id TEXT PRIMARY KEY REFERENCES hannah_users(id) ON DELETE CASCADE,
        policy TEXT NOT NULL,
        stopped_at BIGINT,
        updated_at BIGINT NOT NULL
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_grants (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        service TEXT NOT NULL,
        actions TEXT NOT NULL,
        resource TEXT,
        limits TEXT,
        note TEXT,
        created_at BIGINT NOT NULL,
        expires_at BIGINT,
        revoked_at BIGINT,
        last_used_at BIGINT,
        uses INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_integrations (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        account TEXT,
        scopes TEXT,
        meta TEXT,
        key_id TEXT NOT NULL,
        wrapped_key TEXT NOT NULL,
        ciphertext TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        last_ok_at BIGINT,
        last_error TEXT,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_repos (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        host TEXT NOT NULL,
        name TEXT NOT NULL,
        default_branch TEXT,
        settings TEXT NOT NULL,
        overview TEXT,
        indexed_ref TEXT,
        indexed_at BIGINT,
        checked_at BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_coding_tasks (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        repo_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        status TEXT NOT NULL,
        stage TEXT NOT NULL,
        state TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_coding_tasks_recent ON hannah_coding_tasks (user_id, updated_at)",
    ],
  },
  {
    version: 18,
    name: "robots, missions, telemetry and device events",
    // Robots a person enrolled (the registry), the missions HANNAH started on
    // them, a short telemetry history and the events a robot reported. A robot
    // authenticates as itself: its secret is sealed with the vault, and
    // `counter` is the last request number accepted from it (replay
    // protection). Every row is per user; a robot belongs to one account.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_robots (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        name TEXT NOT NULL,
        status TEXT NOT NULL,
        profile TEXT NOT NULL,
        capabilities TEXT NOT NULL,
        safety TEXT NOT NULL,
        permissions TEXT NOT NULL,
        simulated INTEGER NOT NULL DEFAULT 0,
        simulator TEXT,
        state TEXT,
        mode TEXT,
        enroll_hash TEXT,
        enroll_expires_at BIGINT,
        key_id TEXT,
        wrapped_key TEXT,
        ciphertext TEXT,
        counter BIGINT NOT NULL DEFAULT 0,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        enrolled_at BIGINT,
        last_seen_at BIGINT,
        revoked_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE UNIQUE INDEX IF NOT EXISTS hannah_robots_id ON hannah_robots (id)",
      "CREATE INDEX IF NOT EXISTS hannah_robots_enroll ON hannah_robots (enroll_hash)",
      `CREATE TABLE IF NOT EXISTS hannah_robot_missions (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        capability TEXT NOT NULL,
        params TEXT NOT NULL,
        status TEXT NOT NULL,
        action_id TEXT,
        requested_by TEXT,
        seq BIGINT NOT NULL,
        nonce TEXT NOT NULL,
        issued_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        deadline_at BIGINT NOT NULL,
        sent_at BIGINT,
        accepted_at BIGINT,
        finished_at BIGINT,
        cancel_requested_at BIGINT,
        progress TEXT,
        result TEXT,
        verification TEXT,
        error TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robot_missions_robot ON hannah_robot_missions (robot_id, status, created_at)",
      "CREATE INDEX IF NOT EXISTS hannah_robot_missions_recent ON hannah_robot_missions (user_id, created_at)",
      `CREATE TABLE IF NOT EXISTS hannah_robot_telemetry (
        robot_id TEXT NOT NULL,
        at BIGINT NOT NULL,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        sample TEXT NOT NULL,
        PRIMARY KEY (robot_id, at)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_robot_events (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        at BIGINT NOT NULL,
        type TEXT NOT NULL,
        severity TEXT NOT NULL,
        message TEXT NOT NULL,
        source TEXT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robot_events_recent ON hannah_robot_events (robot_id, at)",
    ],
  },
  {
    version: 19,
    name: "robot commissioning, destinations, pause and resume, maintenance",
    // A physical robot's commissioning record, a configuration version that
    // goes up with every change a person makes, destinations a person defined
    // or approved (bound to the map they were made for), a mission's pause and
    // resume requests, and a maintenance log. Additive: existing rows keep
    // working, and existing robots are simply "not yet commissioned".
    statements: [
      "ALTER TABLE hannah_robots ADD COLUMN commissioning TEXT",
      "ALTER TABLE hannah_robots ADD COLUMN config_version INTEGER NOT NULL DEFAULT 1",
      "ALTER TABLE hannah_robot_missions ADD COLUMN pause_requested_at BIGINT",
      "ALTER TABLE hannah_robot_missions ADD COLUMN resume_requested_at BIGINT",
      "ALTER TABLE hannah_robot_missions ADD COLUMN paused_at BIGINT",
      "ALTER TABLE hannah_robot_missions ADD COLUMN control_nonce TEXT",
      `CREATE TABLE IF NOT EXISTS hannah_robot_destinations (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        name TEXT NOT NULL,
        map TEXT NOT NULL,
        frame TEXT NOT NULL,
        x DOUBLE PRECISION NOT NULL,
        y DOUBLE PRECISION NOT NULL,
        yaw DOUBLE PRECISION,
        source TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robot_destinations_robot ON hannah_robot_destinations (robot_id)",
      `CREATE TABLE IF NOT EXISTS hannah_robot_maintenance (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        at BIGINT NOT NULL,
        kind TEXT NOT NULL,
        note TEXT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robot_maintenance_robot ON hannah_robot_maintenance (robot_id, at)",
    ],
  },
  {
    version: 20,
    name: "robot plans",
    // A plan is several robot steps under one approval, run one at a time, with
    // each step's outcome kept as a checkpoint. A mission started by a plan
    // points back at it. Additive.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_robot_plans (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        title TEXT NOT NULL,
        template TEXT,
        steps TEXT NOT NULL,
        status TEXT NOT NULL,
        cursor INTEGER NOT NULL DEFAULT 0,
        priority INTEGER NOT NULL DEFAULT 3,
        action_id TEXT,
        requested_by TEXT,
        error TEXT,
        start_by BIGINT NOT NULL,
        created_at BIGINT NOT NULL,
        started_at BIGINT,
        finished_at BIGINT,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robot_plans_robot ON hannah_robot_plans (robot_id, status)",
      "ALTER TABLE hannah_robot_missions ADD COLUMN plan_id TEXT",
    ],
  },
  {
    version: 21,
    name: "robot camera images",
    // A picture a robot took on request: who owns it, which mission asked for
    // it, what the camera and the detector said about it, the image itself and
    // when it is deleted. Kept for a limited time only. Additive.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_robot_images (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        mission_id TEXT,
        at BIGINT NOT NULL,
        meta TEXT NOT NULL,
        detections TEXT NOT NULL,
        data TEXT NOT NULL,
        bytes INTEGER NOT NULL,
        expires_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robot_images_robot ON hannah_robot_images (robot_id, at)",
    ],
  },
  {
    version: 22,
    name: "device hubs, devices, rules",
    // HANNAH OS: a hub is a computer next to the person's devices that speaks
    // their protocols; a device is one thing reached through a hub, described
    // by a profile; a rule is a simple automation the hub runs by itself.
    // A hub's key and a device's passwords are sealed in the vault. Additive.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_hubs (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        name TEXT NOT NULL,
        status TEXT NOT NULL,
        descriptor TEXT NOT NULL,
        enroll_hash TEXT,
        enroll_expires_at BIGINT,
        key_id TEXT,
        wrapped_key TEXT,
        ciphertext TEXT,
        counter BIGINT NOT NULL DEFAULT 0,
        seq BIGINT NOT NULL DEFAULT 0,
        config_version INTEGER NOT NULL DEFAULT 1,
        reported_config INTEGER NOT NULL DEFAULT 0,
        rules_suspended INTEGER NOT NULL DEFAULT 0,
        discovered TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        enrolled_at BIGINT,
        last_seen_at BIGINT,
        revoked_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE UNIQUE INDEX IF NOT EXISTS hannah_hubs_id ON hannah_hubs (id)",
      "CREATE INDEX IF NOT EXISTS hannah_hubs_enroll ON hannah_hubs (enroll_hash)",
      `CREATE TABLE IF NOT EXISTS hannah_devices (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        hub_id TEXT NOT NULL,
        name TEXT NOT NULL,
        location TEXT,
        status TEXT NOT NULL,
        profile_source TEXT NOT NULL,
        profile TEXT NOT NULL,
        settings TEXT NOT NULL,
        key_id TEXT,
        wrapped_key TEXT,
        ciphertext TEXT,
        writable TEXT NOT NULL,
        always_ask TEXT NOT NULL,
        verification TEXT,
        state TEXT,
        last_seen_at BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_devices_hub ON hannah_devices (hub_id)",
      `CREATE TABLE IF NOT EXISTS hannah_device_commands (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        hub_id TEXT NOT NULL,
        device_id TEXT,
        type TEXT NOT NULL,
        payload TEXT NOT NULL,
        status TEXT NOT NULL,
        seq BIGINT NOT NULL,
        action_id TEXT,
        requested_by TEXT,
        created_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        sent_at BIGINT,
        finished_at BIGINT,
        result TEXT,
        error TEXT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_device_commands_hub ON hannah_device_commands (hub_id, status)",
      `CREATE TABLE IF NOT EXISTS hannah_device_rules (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        hub_id TEXT NOT NULL,
        name TEXT NOT NULL,
        spec TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        status TEXT,
        action_id TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_device_events (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        hub_id TEXT,
        device_id TEXT,
        rule_id TEXT,
        at BIGINT NOT NULL,
        type TEXT NOT NULL,
        severity TEXT NOT NULL,
        message TEXT NOT NULL,
        source TEXT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_device_events_at ON hannah_device_events (user_id, at)",
      `CREATE TABLE IF NOT EXISTS hannah_device_readings (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        device_id TEXT NOT NULL,
        point TEXT NOT NULL,
        at BIGINT NOT NULL,
        value TEXT NOT NULL,
        PRIMARY KEY (user_id, device_id, point, at)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_device_profiles (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        source TEXT NOT NULL,
        profile TEXT NOT NULL,
        evidence TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
    ],
  },
  {
    version: 23,
    name: "publisher keys for signed profiles",
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_publisher_keys (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        key_id TEXT NOT NULL,
        owner TEXT NOT NULL,
        public_key TEXT NOT NULL,
        revoked_at BIGINT,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, key_id)
      )`,
    ],
  },
  {
    version: 24,
    name: "hub update status",
    statements: [
      "ALTER TABLE hannah_hubs ADD COLUMN update_status TEXT",
    ],
  },
  {
    version: 25,
    name: "staged hub update rollouts",
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_update_rollouts (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        version TEXT NOT NULL,
        size INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        url TEXT NOT NULL,
        cohort_size INTEGER NOT NULL,
        kind TEXT NOT NULL DEFAULT 'update',
        rollback_to TEXT,
        status TEXT NOT NULL,
        detail TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_update_rollout_targets (
        user_id TEXT NOT NULL,
        rollout_id TEXT NOT NULL,
        hub_id TEXT NOT NULL,
        hub_name TEXT NOT NULL,
        ordinal INTEGER NOT NULL,
        status TEXT NOT NULL,
        command_id TEXT,
        detail TEXT,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, rollout_id, hub_id),
        FOREIGN KEY (user_id, rollout_id) REFERENCES hannah_update_rollouts(user_id, id) ON DELETE CASCADE
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_update_rollout_targets_order ON hannah_update_rollout_targets (user_id, rollout_id, ordinal)",
      "CREATE INDEX IF NOT EXISTS hannah_update_rollouts_status ON hannah_update_rollouts (user_id, status, updated_at)",
    ],
  },
  {
    version: 26,
    name: "AI workforce: bots, teams, computers, memory, skills, routines, approvals, artifacts",
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_teams (
        id TEXT PRIMARY KEY,
        owner_user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        description TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_team_members (
        team_id TEXT NOT NULL REFERENCES hannah_teams(id) ON DELETE CASCADE,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        role TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (team_id, user_id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_org_policies (
        team_id TEXT PRIMARY KEY REFERENCES hannah_teams(id) ON DELETE CASCADE,
        rules TEXT,
        updated_at BIGINT NOT NULL
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_bots (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        team_id TEXT,
        name TEXT NOT NULL,
        avatar TEXT,
        description TEXT,
        role TEXT,
        template TEXT,
        personality TEXT,
        instructions TEXT,
        responsibilities TEXT,
        skills TEXT,
        apps TEXT,
        tools TEXT,
        memory_config TEXT,
        model_prefs TEXT,
        computer_access TEXT,
        file_access TEXT,
        permissions TEXT,
        autonomy TEXT NOT NULL DEFAULT 'approval',
        notifications TEXT,
        limits TEXT,
        status TEXT NOT NULL DEFAULT 'draft',
        visibility TEXT NOT NULL DEFAULT 'private',
        version INTEGER NOT NULL DEFAULT 1,
        config_hash TEXT,
        published_at BIGINT,
        archived_at BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_bots_team ON hannah_bots (team_id, visibility)",
      `CREATE TABLE IF NOT EXISTS hannah_bot_versions (
        user_id TEXT NOT NULL,
        bot_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        config TEXT NOT NULL,
        author_user_id TEXT,
        note TEXT,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, bot_id, version)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_workforce_memory (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        bot_id TEXT,
        team_id TEXT,
        project TEXT,
        scope TEXT NOT NULL,
        kind TEXT NOT NULL,
        content TEXT NOT NULL,
        provenance TEXT,
        confidence REAL,
        source TEXT,
        verified_at BIGINT,
        expires_at BIGINT,
        sensitive INTEGER NOT NULL DEFAULT 0,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_workforce_memory_lookup ON hannah_workforce_memory (user_id, bot_id, scope, updated_at)",
      `CREATE TABLE IF NOT EXISTS hannah_computers (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        bot_id TEXT,
        team_id TEXT,
        name TEXT NOT NULL,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        workspace_key TEXT NOT NULL,
        image TEXT,
        risk TEXT,
        permissions TEXT,
        limits TEXT,
        retention_days INTEGER,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        last_started_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_computer_sessions (
        user_id TEXT NOT NULL,
        id TEXT NOT NULL,
        computer_id TEXT NOT NULL,
        bot_id TEXT,
        task_id TEXT,
        status TEXT NOT NULL,
        url TEXT,
        tabs TEXT,
        checkpoint TEXT,
        activity TEXT,
        started_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        ended_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_workforce_tasks (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        parent_id TEXT,
        bot_id TEXT,
        team_id TEXT,
        title TEXT NOT NULL,
        objective TEXT NOT NULL,
        status TEXT NOT NULL,
        depth INTEGER NOT NULL DEFAULT 0,
        depends_on TEXT,
        inputs TEXT,
        deliverable TEXT,
        acceptance TEXT,
        deadline BIGINT,
        priority TEXT,
        project TEXT,
        result TEXT,
        error TEXT,
        continuation TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        started_at BIGINT,
        finished_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_workforce_tasks_status ON hannah_workforce_tasks (user_id, status, updated_at)",
      `CREATE TABLE IF NOT EXISTS hannah_task_handoffs (
        user_id TEXT NOT NULL,
        id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        from_bot_id TEXT,
        to_bot_id TEXT NOT NULL,
        note TEXT,
        status TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_workforce_skills (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        team_id TEXT,
        name TEXT NOT NULL,
        description TEXT,
        when_to_use TEXT,
        inputs TEXT,
        apps TEXT,
        permissions TEXT,
        steps TEXT,
        decision_rules TEXT,
        outputs TEXT,
        failure_handling TEXT,
        safety TEXT,
        status TEXT NOT NULL,
        source TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        tests TEXT,
        published_at BIGINT,
        archived_at BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_skill_versions (
        user_id TEXT NOT NULL,
        skill_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        definition TEXT NOT NULL,
        note TEXT,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, skill_id, version)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_teach_sessions (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        bot_id TEXT,
        computer_id TEXT,
        title TEXT NOT NULL,
        status TEXT NOT NULL,
        consent TEXT,
        events TEXT,
        skill_id TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        ended_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_routines (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        bot_id TEXT,
        team_id TEXT,
        name TEXT NOT NULL,
        description TEXT,
        skill_id TEXT,
        mode TEXT NOT NULL,
        trigger TEXT,
        timezone TEXT,
        status TEXT NOT NULL,
        next_run_at BIGINT,
        last_run_at BIGINT,
        run_count INTEGER NOT NULL DEFAULT 0,
        failure_count INTEGER NOT NULL DEFAULT 0,
        notifications TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_routines_due ON hannah_routines (status, next_run_at)",
      `CREATE TABLE IF NOT EXISTS hannah_routine_runs (
        user_id TEXT NOT NULL,
        id TEXT NOT NULL,
        routine_id TEXT NOT NULL,
        status TEXT NOT NULL,
        trigger TEXT,
        planned_for BIGINT,
        started_at BIGINT,
        finished_at BIGINT,
        result TEXT,
        error TEXT,
        task_id TEXT,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_workforce_secrets (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        name TEXT NOT NULL,
        application TEXT,
        kind TEXT NOT NULL,
        key_id TEXT NOT NULL,
        wrapped_key TEXT NOT NULL,
        ciphertext TEXT NOT NULL,
        hint TEXT,
        scopes TEXT,
        bot_ids TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        last_used_at BIGINT,
        revoked_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_workforce_approvals (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        bot_id TEXT,
        task_id TEXT,
        team_id TEXT,
        action TEXT NOT NULL,
        title TEXT NOT NULL,
        target TEXT,
        risk TEXT NOT NULL,
        status TEXT NOT NULL,
        payload TEXT,
        decision TEXT,
        reason TEXT,
        requested_at BIGINT NOT NULL,
        decided_at BIGINT,
        expires_at BIGINT,
        decided_by TEXT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_workforce_approvals_open ON hannah_workforce_approvals (user_id, status, requested_at)",
      `CREATE TABLE IF NOT EXISTS hannah_workforce_policies (
        scope_kind TEXT NOT NULL,
        scope_id TEXT NOT NULL,
        rules TEXT,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (scope_kind, scope_id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_artifacts (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        team_id TEXT,
        task_id TEXT,
        bot_id TEXT,
        name TEXT NOT NULL,
        type TEXT,
        size BIGINT,
        sha256 TEXT,
        storage_key TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        parent_artifact_id TEXT,
        source TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_artifacts_task ON hannah_artifacts (user_id, task_id, created_at)",
      `CREATE TABLE IF NOT EXISTS hannah_proactive_settings (
        user_id TEXT PRIMARY KEY REFERENCES hannah_users(id) ON DELETE CASCADE,
        settings TEXT NOT NULL,
        updated_at BIGINT NOT NULL
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_proactive_offers (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        body TEXT,
        source TEXT,
        status TEXT NOT NULL,
        action TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_meetings (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        team_id TEXT,
        bot_id TEXT,
        provider TEXT,
        title TEXT NOT NULL,
        starts_at BIGINT,
        ends_at BIGINT,
        status TEXT NOT NULL,
        consent TEXT,
        participants TEXT,
        transcript TEXT,
        notes TEXT,
        actions TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_workforce_events (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        kind TEXT NOT NULL,
        bot_id TEXT,
        task_id TEXT,
        computer_id TEXT,
        severity TEXT NOT NULL,
        detail TEXT,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_workforce_events_recent ON hannah_workforce_events (user_id, created_at)",
    ],
  },
  {
    version: 27,
    name: "robot os bridge envelopes",
    // Onboard HANNAH Robot OS sends signed envelopes (telemetry, events, acks).
    // Each envelope id is accepted once; an owner is linked when the robot is
    // registered or configured explicitly. Additive; no existing row is changed.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_robot_os_envelopes (
        envelope_id TEXT PRIMARY KEY,
        user_id TEXT REFERENCES hannah_users(id) ON DELETE CASCADE,
        robot_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        ts_ms BIGINT NOT NULL,
        received_at BIGINT NOT NULL,
        signature TEXT NOT NULL,
        payload TEXT NOT NULL
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robot_os_envelopes_owner ON hannah_robot_os_envelopes (user_id, received_at)",
      "CREATE INDEX IF NOT EXISTS hannah_robot_os_envelopes_robot ON hannah_robot_os_envelopes (robot_id, received_at)",
    ],
  },
  {
    version: 28,
    name: "robot os signed commands",
    // Parent HANNAH -> onboard Robot OS commands. Every command is signed,
    // expires, and carries a one-time nonce. Only an approved action queues one.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_robot_os_commands (
        id TEXT PRIMARY KEY,
        user_id TEXT REFERENCES hannah_users(id) ON DELETE CASCADE,
        robot_id TEXT NOT NULL,
        capability TEXT NOT NULL,
        params TEXT NOT NULL,
        issued_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        nonce TEXT NOT NULL,
        signature TEXT NOT NULL,
        status TEXT NOT NULL,
        ack_reason TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robot_os_commands_pending ON hannah_robot_os_commands (robot_id, status, expires_at)",
      "CREATE INDEX IF NOT EXISTS hannah_robot_os_commands_owner ON hannah_robot_os_commands (user_id, created_at)",
    ],
  },
  {
    version: 29,
    name: "AI workforce: teammate conversations",
    // One person's conversation with one teammate. Rows are keyed by the person,
    // so a published team teammate never shows one member's chat to another.
    // Additive; no existing row is changed.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_workforce_messages (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        bot_id TEXT NOT NULL,
        task_id TEXT,
        reply_to TEXT,
        role TEXT NOT NULL,
        kind TEXT NOT NULL,
        content TEXT NOT NULL,
        data TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_workforce_messages_thread ON hannah_workforce_messages (user_id, bot_id, created_at)",
      "CREATE INDEX IF NOT EXISTS hannah_workforce_messages_task ON hannah_workforce_messages (user_id, task_id, created_at)",
    ],
  },
  {
    version: 30,
    name: "AI workforce: notifications, their delivery log, and desktop jobs",
    // Where a person wants workforce notifications (chat apps, webhooks), a
    // record of every delivery attempt (including ones held for quiet hours),
    // and jobs a teammate sends to the person's desktop app, which asks there
    // before running each one. Additive; no existing row is changed.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_workforce_notify_settings (
        user_id TEXT PRIMARY KEY REFERENCES hannah_users(id) ON DELETE CASCADE,
        settings TEXT NOT NULL,
        updated_at BIGINT NOT NULL
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_workforce_deliveries (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        event_id TEXT,
        event_kind TEXT NOT NULL,
        target TEXT NOT NULL,
        status TEXT NOT NULL,
        detail TEXT,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_workforce_deliveries_recent ON hannah_workforce_deliveries (user_id, created_at)",
      `CREATE TABLE IF NOT EXISTS hannah_workforce_local_jobs (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        bot_id TEXT,
        computer_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        input TEXT NOT NULL,
        status TEXT NOT NULL,
        device_id TEXT,
        device_name TEXT,
        claimed_at BIGINT,
        result TEXT,
        error TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_workforce_local_jobs_pending ON hannah_workforce_local_jobs (user_id, status, expires_at)",
    ],
  },
  {
    version: 31,
    name: "Robots: a per-robot mission number counter",
    // A robot refuses a mission whose number isn't above every one it took.
    // Numbers came from the server's clock, so two instances in the same
    // millisecond, or a clock step back, could repeat one. Each number is now
    // claimed from this counter with a compare-and-swap. Additive; 0 means
    // "not used yet", and the first claim starts above every stored mission.
    statements: [
      "ALTER TABLE hannah_robots ADD COLUMN mission_seq BIGINT NOT NULL DEFAULT 0",
    ],
  },
  {
    version: 32,
    name: "Shared conversation links",
    // A read-only copy of chat messages the person chose to publish. Chat
    // history lives on the device; only this snapshot, taken when the link is
    // made, is uploaded. Revoking a link deletes its row, so the page stops
    // working at once; deleting the account removes every link (cascade).
    // Additive; no existing row is changed.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_shared_conversations (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        snapshot TEXT NOT NULL,
        message_count INTEGER NOT NULL,
        created_at BIGINT NOT NULL
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_shared_conversations_owner ON hannah_shared_conversations (user_id, created_at)",
    ],
  },
  {
    version: 33,
    name: "Robot black box: event timeline, recording segments, settings",
    // What a robot's black box uploads: event summaries (one row each, with
    // the robot's own id so an upload sent twice is stored once, the robot's
    // timestamp and how sure the robot was of its clock), and the metadata of
    // raw recording segments the owner allowed to be uploaded. The segment's
    // bytes are in file storage (server/robotics/blackbox_store.js), never in
    // a row. Every row expires; deleting the robot's black box data or the
    // account removes them. Additive; no existing row is changed.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_robot_blackbox_events (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        robot_event_id TEXT NOT NULL,
        device_id TEXT,
        at BIGINT NOT NULL,
        received_at BIGINT NOT NULL,
        clock_synced INTEGER NOT NULL,
        clock_uncertainty_ms BIGINT,
        source TEXT NOT NULL,
        type TEXT NOT NULL,
        mission_id TEXT,
        severity TEXT NOT NULL,
        summary TEXT NOT NULL,
        details TEXT,
        data_refs TEXT,
        sensitivity TEXT NOT NULL,
        simulated INTEGER NOT NULL,
        origin TEXT NOT NULL,
        expires_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE UNIQUE INDEX IF NOT EXISTS hannah_robot_blackbox_events_once ON hannah_robot_blackbox_events (user_id, robot_id, robot_event_id)",
      "CREATE INDEX IF NOT EXISTS hannah_robot_blackbox_events_time ON hannah_robot_blackbox_events (user_id, robot_id, at)",
      "CREATE INDEX IF NOT EXISTS hannah_robot_blackbox_events_mission ON hannah_robot_blackbox_events (user_id, mission_id)",
      "CREATE INDEX IF NOT EXISTS hannah_robot_blackbox_events_expiry ON hannah_robot_blackbox_events (expires_at)",
      `CREATE TABLE IF NOT EXISTS hannah_robot_blackbox_segments (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        stream TEXT NOT NULL,
        topics TEXT NOT NULL,
        from_at BIGINT,
        to_at BIGINT,
        records INTEGER NOT NULL,
        bytes INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        storage_key TEXT NOT NULL,
        sensitivity TEXT NOT NULL,
        simulated INTEGER NOT NULL,
        verified INTEGER NOT NULL,
        uploaded_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robot_blackbox_segments_robot ON hannah_robot_blackbox_segments (user_id, robot_id, from_at)",
      "CREATE INDEX IF NOT EXISTS hannah_robot_blackbox_segments_expiry ON hannah_robot_blackbox_segments (expires_at)",
      `CREATE TABLE IF NOT EXISTS hannah_robot_blackbox_settings (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        robot_id TEXT NOT NULL,
        settings TEXT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, robot_id)
      )`,
    ],
  },
  {
    version: 34,
    name: "Robots: operating modes, autonomy policies, safety audit and teleoperation sessions",
    // A robot's operating mode (NULL means the default for its kind: Mission
    // Autonomy for a simulation, Supervised Autonomy for a physical robot) and
    // a counter so the robot only takes a newer mode. Where each mission came
    // from, for the mode rules on the robot. Autonomy policies per account and
    // per team (set by an owner or manager). An append-only audit of mode,
    // profile, policy and teleoperation changes. Teleoperation sessions: at
    // most one open per robot (the partial unique index), so two operators can
    // never hold the same robot. Additive; no existing row is changed.
    statements: [
      "ALTER TABLE hannah_robots ADD COLUMN operating_mode TEXT",
      "ALTER TABLE hannah_robots ADD COLUMN mode_seq BIGINT NOT NULL DEFAULT 0",
      "ALTER TABLE hannah_robots ADD COLUMN mode_changed_at BIGINT",
      "ALTER TABLE hannah_robot_missions ADD COLUMN origin TEXT",
      `CREATE TABLE IF NOT EXISTS hannah_robot_autonomy_policies (
        scope TEXT NOT NULL,
        scope_id TEXT NOT NULL,
        policy TEXT NOT NULL,
        missions TEXT NOT NULL,
        updated_by TEXT,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (scope, scope_id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_robot_safety_audit (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT,
        at BIGINT NOT NULL,
        kind TEXT NOT NULL,
        actor TEXT NOT NULL,
        summary TEXT NOT NULL,
        detail TEXT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robot_safety_audit_robot ON hannah_robot_safety_audit (user_id, robot_id, at)",
      `CREATE TABLE IF NOT EXISTS hannah_robot_teleop_sessions (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        operator TEXT NOT NULL,
        operator_session TEXT,
        token_hash TEXT NOT NULL,
        status TEXT NOT NULL,
        steps TEXT NOT NULL,
        previous_mode TEXT,
        limits TEXT NOT NULL,
        cmd TEXT,
        cmd_seq BIGINT NOT NULL DEFAULT 0,
        cmd_received_at BIGINT,
        cmd_expires_at BIGINT,
        delivered_seq BIGINT NOT NULL DEFAULT 0,
        delivered_at BIGINT,
        acked_seq BIGINT NOT NULL DEFAULT 0,
        acked_at BIGINT,
        last_input_at BIGINT,
        created_at BIGINT NOT NULL,
        activated_at BIGINT,
        updated_at BIGINT NOT NULL,
        ended_at BIGINT,
        end_reason TEXT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE UNIQUE INDEX IF NOT EXISTS hannah_robot_teleop_one_open ON hannah_robot_teleop_sessions (robot_id) WHERE status IN ('activating', 'active')",
      "CREATE INDEX IF NOT EXISTS hannah_robot_teleop_robot ON hannah_robot_teleop_sessions (robot_id, status)",
    ],
  },
  {
    version: 35,
    name: "Robot operations: sim-to-real deployments, update packages, staged rollouts and firmware",
    // Simulator runs and their baselines, sim-to-real deployment records, the
    // publisher keys an account pins, signed update packages, staged rollouts,
    // what each robot has installed, firmware operations and their audit trail.
    // Every row belongs to one account. Additive; no existing row is changed.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_robotops_keys (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        key_id TEXT NOT NULL,
        owner TEXT NOT NULL,
        public_key TEXT NOT NULL,
        added_at BIGINT NOT NULL,
        revoked_at BIGINT,
        PRIMARY KEY (user_id, key_id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_robotops_packages (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        package_id TEXT NOT NULL,
        version TEXT NOT NULL,
        kind TEXT NOT NULL,
        manifest TEXT NOT NULL,
        key_id TEXT NOT NULL,
        uploaded_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE UNIQUE INDEX IF NOT EXISTS hannah_robotops_packages_version ON hannah_robotops_packages (user_id, package_id, version)",
      `CREATE TABLE IF NOT EXISTS hannah_robotops_sim_runs (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        deployment_id TEXT,
        suite TEXT NOT NULL,
        profile TEXT NOT NULL,
        overrides TEXT NOT NULL,
        status TEXT NOT NULL,
        summary TEXT,
        report TEXT,
        error TEXT,
        created_at BIGINT NOT NULL,
        finished_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robotops_sim_runs_suite ON hannah_robotops_sim_runs (user_id, suite, created_at)",
      "CREATE INDEX IF NOT EXISTS hannah_robotops_sim_runs_deployment ON hannah_robotops_sim_runs (user_id, deployment_id, created_at)",
      `CREATE TABLE IF NOT EXISTS hannah_robotops_baselines (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        suite TEXT NOT NULL,
        run_id TEXT NOT NULL,
        set_by TEXT NOT NULL,
        set_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, suite)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_robotops_deployments (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        title TEXT NOT NULL,
        stage TEXT NOT NULL,
        status TEXT NOT NULL,
        record TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robotops_deployments_robot ON hannah_robotops_deployments (user_id, robot_id, updated_at)",
      `CREATE TABLE IF NOT EXISTS hannah_robotops_rollouts (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        package_row TEXT NOT NULL,
        status TEXT NOT NULL,
        record TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robotops_rollouts_recent ON hannah_robotops_rollouts (user_id, updated_at)",
      `CREATE TABLE IF NOT EXISTS hannah_robotops_installed (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        robot_id TEXT NOT NULL,
        package_id TEXT NOT NULL,
        version TEXT NOT NULL,
        previous_version TEXT,
        rollout_id TEXT,
        installed_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, robot_id, package_id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_robotops_firmware (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        status TEXT NOT NULL,
        record TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_robotops_audit (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        at BIGINT NOT NULL,
        subject_type TEXT NOT NULL,
        subject_id TEXT NOT NULL,
        event TEXT NOT NULL,
        actor TEXT NOT NULL,
        detail TEXT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robotops_audit_subject ON hannah_robotops_audit (user_id, subject_type, subject_id, at)",
    ],
  },
  {
    version: 36,
    name: "Robot interoperability, zero-trust device identity, hardware packages",
    // Interop: robots reached through another adapter than HANNAH's own link
    // (VDA 5050 over MQTT), and the normalized missions sent to them.
    // Zero trust: one identity per device with its public key and its current
    // certificate from the account's CA (the CA key is sealed in the vault),
    // short-lived credentials stored only as hashes, revoked certificate
    // serials, a durable nonce store for replay protection that holds across
    // server instances, the account's device policy, and the security audit.
    // Packages: verified hardware packages, where each is installed with which
    // permissions and hardware interfaces, and revocations. hannah_robots
    // gains when its secret was last replaced. Additive; no row is changed.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_interop_robots (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        adapter TEXT NOT NULL,
        name TEXT NOT NULL,
        simulated INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL,
        config TEXT NOT NULL,
        factsheet TEXT,
        state TEXT,
        connection_state TEXT,
        last_state_at BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE UNIQUE INDEX IF NOT EXISTS hannah_interop_robots_id ON hannah_interop_robots (id)",
      `CREATE TABLE IF NOT EXISTS hannah_interop_missions (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        adapter TEXT NOT NULL,
        mission TEXT NOT NULL,
        params TEXT NOT NULL,
        status TEXT NOT NULL,
        vendor_ref TEXT,
        action_id TEXT,
        detail TEXT,
        error TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        finished_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_interop_missions_robot ON hannah_interop_missions (robot_id, status, created_at)",
      `CREATE TABLE IF NOT EXISTS hannah_device_identities (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        device_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        hardware_id TEXT,
        public_key TEXT,
        key_fingerprint TEXT,
        cert_serial TEXT,
        cert_pem TEXT,
        cert_not_after BIGINT,
        challenge_hash TEXT,
        challenge_expires_at BIGINT,
        reason TEXT,
        first_seen_at BIGINT,
        last_seen_at BIGINT,
        enrolled_at BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, device_id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_device_identities_device ON hannah_device_identities (device_id)",
      `CREATE TABLE IF NOT EXISTS hannah_device_credentials (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        device_id TEXT NOT NULL,
        token_hash TEXT NOT NULL,
        scope TEXT NOT NULL,
        issued_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        revoked_at BIGINT,
        replaced_by TEXT
      )`,
      "CREATE UNIQUE INDEX IF NOT EXISTS hannah_device_credentials_hash ON hannah_device_credentials (token_hash)",
      "CREATE INDEX IF NOT EXISTS hannah_device_credentials_device ON hannah_device_credentials (user_id, device_id)",
      `CREATE TABLE IF NOT EXISTS hannah_account_ca (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        purpose TEXT NOT NULL,
        cert_pem TEXT NOT NULL,
        key_id TEXT NOT NULL,
        wrapped_key TEXT NOT NULL,
        ciphertext TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, purpose)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_cert_revocations (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        serial TEXT NOT NULL,
        device_id TEXT,
        reason TEXT,
        revoked_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, serial)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_nonces (
        scope TEXT NOT NULL,
        nonce TEXT NOT NULL,
        expires_at BIGINT NOT NULL,
        PRIMARY KEY (scope, nonce)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_nonces_expiry ON hannah_nonces (expires_at)",
      `CREATE TABLE IF NOT EXISTS hannah_device_policy (
        user_id TEXT PRIMARY KEY REFERENCES hannah_users(id) ON DELETE CASCADE,
        policy TEXT NOT NULL,
        updated_at BIGINT NOT NULL
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_security_audit (
        id TEXT PRIMARY KEY,
        user_id TEXT REFERENCES hannah_users(id) ON DELETE CASCADE,
        at BIGINT NOT NULL,
        device_id TEXT,
        kind TEXT NOT NULL,
        decision TEXT NOT NULL,
        reason TEXT,
        detail TEXT
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_security_audit_recent ON hannah_security_audit (user_id, at)",
      `CREATE TABLE IF NOT EXISTS hannah_hw_packages (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        package_id TEXT NOT NULL,
        version TEXT NOT NULL,
        kind TEXT NOT NULL,
        manifest TEXT NOT NULL,
        files TEXT NOT NULL,
        publisher_key_id TEXT NOT NULL,
        verification TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, package_id, version)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_hw_installs (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        package_id TEXT NOT NULL,
        target TEXT NOT NULL,
        version TEXT NOT NULL,
        previous_version TEXT,
        permissions TEXT NOT NULL,
        interfaces TEXT NOT NULL,
        status TEXT NOT NULL,
        history TEXT NOT NULL,
        installed_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, package_id, target)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_hw_revocations (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        package_id TEXT NOT NULL,
        version TEXT NOT NULL,
        reason TEXT NOT NULL,
        revoked_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, package_id, version)
      )`,
      "ALTER TABLE hannah_robots ADD COLUMN secret_rotated_at BIGINT",
      // A rotated secret waits here, sealed, until the robot's first request signed with it.
      "ALTER TABLE hannah_robots ADD COLUMN pending_key_id TEXT",
      "ALTER TABLE hannah_robots ADD COLUMN pending_wrapped_key TEXT",
      "ALTER TABLE hannah_robots ADD COLUMN pending_ciphertext TEXT",
    ],
  },
  {
    version: 37,
    name: "Device Intelligence Graph and edge resource reports",
    // The graph: entities (robots, sensors, machines, rooms, workflows…) and
    // typed, versioned relationships between them. Nothing is updated in
    // place: a change closes the old row (valid_to) and adds a new one, so
    // the graph can be read as it was at any time, with who or what said so
    // (source). Each row belongs to one account and, when shared, one team;
    // workspace and project narrow it further. Edge resource reports are what
    // a robot's onboard Edge Resource Manager measured, kept for a bounded
    // time. Additive; no existing row is changed.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_graph_nodes (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        team_id TEXT REFERENCES hannah_teams(id) ON DELETE CASCADE,
        workspace_id TEXT,
        project_id TEXT,
        type TEXT NOT NULL,
        ref TEXT,
        name TEXT NOT NULL,
        props TEXT NOT NULL,
        source TEXT NOT NULL,
        valid_from BIGINT NOT NULL,
        valid_to BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
      )`,
      "CREATE UNIQUE INDEX IF NOT EXISTS hannah_graph_nodes_ref ON hannah_graph_nodes (user_id, ref) WHERE ref IS NOT NULL AND valid_to IS NULL",
      "CREATE INDEX IF NOT EXISTS hannah_graph_nodes_owner ON hannah_graph_nodes (user_id, type, valid_to)",
      "CREATE INDEX IF NOT EXISTS hannah_graph_nodes_team ON hannah_graph_nodes (team_id, type, valid_to)",
      `CREATE TABLE IF NOT EXISTS hannah_graph_node_versions (
        node_id TEXT NOT NULL REFERENCES hannah_graph_nodes(id) ON DELETE CASCADE,
        version INTEGER NOT NULL,
        name TEXT NOT NULL,
        props TEXT NOT NULL,
        source TEXT NOT NULL,
        valid_from BIGINT NOT NULL,
        valid_to BIGINT,
        PRIMARY KEY (node_id, version)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_graph_edges (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        team_id TEXT REFERENCES hannah_teams(id) ON DELETE CASCADE,
        workspace_id TEXT,
        project_id TEXT,
        type TEXT NOT NULL,
        type_version INTEGER NOT NULL,
        from_id TEXT NOT NULL REFERENCES hannah_graph_nodes(id) ON DELETE CASCADE,
        to_id TEXT NOT NULL REFERENCES hannah_graph_nodes(id) ON DELETE CASCADE,
        props TEXT NOT NULL,
        source TEXT NOT NULL,
        valid_from BIGINT NOT NULL,
        valid_to BIGINT,
        created_at BIGINT NOT NULL
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_graph_edges_from ON hannah_graph_edges (from_id, valid_to)",
      "CREATE INDEX IF NOT EXISTS hannah_graph_edges_to ON hannah_graph_edges (to_id, valid_to)",
      "CREATE INDEX IF NOT EXISTS hannah_graph_edges_owner ON hannah_graph_edges (user_id, valid_to)",
      `CREATE TABLE IF NOT EXISTS hannah_edge_resource_reports (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        at BIGINT NOT NULL,
        measured_at BIGINT NOT NULL,
        source TEXT NOT NULL,
        status TEXT NOT NULL,
        report TEXT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_edge_resource_reports_robot ON hannah_edge_resource_reports (user_id, robot_id, at)",
    ],
  },
  {
    version: 38,
    name: "Predictive maintenance and self-diagnostics",
    // Maintenance: measurements robots and hubs reported, aggregated into
    // five-minute buckets (count, sum, sum of squares, min, max, last), the
    // baseline computed per component and metric, the findings detectors
    // raised (each labelled measured anomaly, suspected cause or confirmed
    // fault, with the person's verdict for false-positive tracking), and
    // maintenance tasks. Service history stays in hannah_robot_maintenance,
    // which gains the component and the task it closed.
    // Diagnostics: incidents with their lifecycle, recovery attempts with the
    // policy that applied, and an audit trail of every incident and change.
    // Server-wide incidents have no user_id. Additive; no existing row changes.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_maint_series (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        asset_id TEXT NOT NULL,
        component TEXT NOT NULL,
        metric TEXT NOT NULL,
        bucket_at BIGINT NOT NULL,
        asset_kind TEXT NOT NULL,
        unit TEXT,
        source TEXT NOT NULL,
        n INTEGER NOT NULL,
        sum_v DOUBLE PRECISION NOT NULL,
        sumsq_v DOUBLE PRECISION NOT NULL,
        min_v DOUBLE PRECISION NOT NULL,
        max_v DOUBLE PRECISION NOT NULL,
        last_v DOUBLE PRECISION NOT NULL,
        last_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, asset_id, component, metric, bucket_at)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_maint_series_recent ON hannah_maint_series (user_id, asset_id, bucket_at)",
      `CREATE TABLE IF NOT EXISTS hannah_maint_baselines (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        asset_id TEXT NOT NULL,
        component TEXT NOT NULL,
        metric TEXT NOT NULL,
        computed_at BIGINT NOT NULL,
        from_at BIGINT NOT NULL,
        to_at BIGINT NOT NULL,
        stats TEXT NOT NULL,
        PRIMARY KEY (user_id, asset_id, component, metric)
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_maint_findings (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        asset_id TEXT NOT NULL,
        asset_kind TEXT NOT NULL,
        component TEXT NOT NULL,
        metric TEXT,
        label TEXT NOT NULL,
        detector TEXT NOT NULL,
        status TEXT NOT NULL,
        priority TEXT NOT NULL,
        confidence DOUBLE PRECISION NOT NULL,
        simulated INTEGER NOT NULL,
        title TEXT NOT NULL,
        detail TEXT NOT NULL,
        first_seen_at BIGINT NOT NULL,
        last_seen_at BIGINT NOT NULL,
        occurrences INTEGER NOT NULL,
        feedback TEXT,
        feedback_note TEXT,
        feedback_at BIGINT,
        confirmation TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_maint_findings_asset ON hannah_maint_findings (user_id, asset_id, status)",
      "CREATE INDEX IF NOT EXISTS hannah_maint_findings_print ON hannah_maint_findings (user_id, fingerprint, status)",
      `CREATE TABLE IF NOT EXISTS hannah_maint_tasks (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        asset_id TEXT NOT NULL,
        component TEXT,
        finding_id TEXT,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        note TEXT,
        status TEXT NOT NULL,
        due_at BIGINT,
        reminder_id TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        done_at BIGINT,
        done_note TEXT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_maint_tasks_asset ON hannah_maint_tasks (user_id, asset_id, status)",
      "ALTER TABLE hannah_robot_maintenance ADD COLUMN component TEXT",
      "ALTER TABLE hannah_robot_maintenance ADD COLUMN task_id TEXT",
      // Diagnostics' "reconnect device": a change to this number changes the
      // device's entry in its hub's signed configuration, so the hub stops and
      // restarts that device's adapter. 0 leaves the entry exactly as before.
      "ALTER TABLE hannah_devices ADD COLUMN reconnect_seq INTEGER NOT NULL DEFAULT 0",
      `CREATE TABLE IF NOT EXISTS hannah_diag_incidents (
        id TEXT PRIMARY KEY,
        user_id TEXT REFERENCES hannah_users(id) ON DELETE CASCADE,
        scope TEXT NOT NULL,
        target_id TEXT NOT NULL,
        subsystem TEXT NOT NULL,
        component TEXT NOT NULL,
        problem TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        severity TEXT NOT NULL,
        status TEXT NOT NULL,
        title TEXT NOT NULL,
        detail TEXT NOT NULL,
        occurrences INTEGER NOT NULL,
        opened_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        resolved_at BIGINT
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_diag_incidents_owner ON hannah_diag_incidents (user_id, status, updated_at)",
      "CREATE INDEX IF NOT EXISTS hannah_diag_incidents_print ON hannah_diag_incidents (fingerprint, status)",
      `CREATE TABLE IF NOT EXISTS hannah_diag_recoveries (
        id TEXT PRIMARY KEY,
        incident_id TEXT,
        user_id TEXT REFERENCES hannah_users(id) ON DELETE CASCADE,
        action TEXT NOT NULL,
        policy TEXT NOT NULL,
        status TEXT NOT NULL,
        target_id TEXT NOT NULL,
        requested_by TEXT NOT NULL,
        action_record_id TEXT,
        params TEXT NOT NULL,
        result TEXT,
        verification TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_diag_recoveries_incident ON hannah_diag_recoveries (incident_id, created_at)",
      `CREATE TABLE IF NOT EXISTS hannah_ops_audit (
        id TEXT PRIMARY KEY,
        user_id TEXT REFERENCES hannah_users(id) ON DELETE CASCADE,
        at BIGINT NOT NULL,
        area TEXT NOT NULL,
        subject_id TEXT,
        actor TEXT NOT NULL,
        event TEXT NOT NULL,
        detail TEXT
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_ops_audit_owner ON hannah_ops_audit (user_id, at)",
      "CREATE INDEX IF NOT EXISTS hannah_ops_audit_subject ON hannah_ops_audit (subject_id, at)",
    ],
  },
  {
    version: 39,
    name: "Robot traffic reservations, robot package installs and the package revocation list",
    // Traffic: the path segments, nodes and zones a robot asked to use on its
    // map, for a time window; granted, waiting in the queue, or ended (with
    // why). Packages: robot packages sent to a robot as a signed install
    // command and what the robot answered, and the account's revocation list
    // (a publisher key or a package hash). Every row belongs to one account.
    // Additive; no existing row is changed.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_robot_traffic (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        map TEXT NOT NULL,
        resources TEXT NOT NULL,
        priority INTEGER NOT NULL,
        plan_id TEXT,
        status TEXT NOT NULL,
        reason TEXT,
        requested_at BIGINT NOT NULL,
        granted_at BIGINT,
        expires_at BIGINT,
        window_ms BIGINT NOT NULL,
        wait_until BIGINT NOT NULL,
        ended_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robot_traffic_map ON hannah_robot_traffic (user_id, map, status)",
      `CREATE TABLE IF NOT EXISTS hannah_robot_package_installs (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        robot_id TEXT NOT NULL,
        package_id TEXT NOT NULL,
        version TEXT NOT NULL,
        package_hash TEXT NOT NULL,
        key_id TEXT NOT NULL,
        status TEXT NOT NULL,
        command_id TEXT,
        reason TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_robot_package_installs_robot ON hannah_robot_package_installs (user_id, robot_id)",
      "CREATE INDEX IF NOT EXISTS hannah_robot_package_installs_command ON hannah_robot_package_installs (command_id)",
      `CREATE TABLE IF NOT EXISTS hannah_robot_package_revocations (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        value TEXT NOT NULL,
        reason TEXT NOT NULL,
        revoked_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, kind, value)
      )`,
    ],
  },
  {
    version: 40,
    name: "Account-level assistant pause",
    // One row per account that has ever paused its assistants. While paused is
    // 1, the workforce runner holds queued tasks, routines don't fire,
    // proactive suggestions aren't created and local desktop jobs aren't handed
    // out. Resuming is an explicit call. Additive; no existing row is changed.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_assistant_pause (
        user_id TEXT PRIMARY KEY REFERENCES hannah_users(id) ON DELETE CASCADE,
        paused INTEGER NOT NULL DEFAULT 0,
        reason TEXT,
        since BIGINT,
        updated_at BIGINT NOT NULL
      )`,
    ],
  },
  {
    version: 41,
    name: "Workforce run ownership token",
    // Each runner claim writes a fresh run_token, and the runner refreshes
    // run_seen_at at every checkpoint. A second runner can't claim a task while
    // another run still holds a live token, so pausing and resuming inside one
    // step never starts two runners on the same task. The token is cleared when
    // the run returns; a token not seen for the stale-run interval is treated as
    // a run that died. Additive; existing rows get NULL (no run in progress).
    statements: [
      "ALTER TABLE hannah_workforce_tasks ADD COLUMN run_token TEXT",
      "ALTER TABLE hannah_workforce_tasks ADD COLUMN run_seen_at BIGINT",
    ],
  },
  {
    version: 42,
    name: "Account change sequence for live sync",
    // hannah_account_seq: one counter per account, bumped in the same
    // transaction as every account-data write and with every device-task
    // write. hannah_account_changes: the sequence number at which each
    // namespace last changed, so GET /api/account/changes?since=N can name
    // exactly what changed after N. One row per account and namespace, so the
    // table stays small without pruning. Additive; no existing row is changed.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_account_seq (
        user_id TEXT PRIMARY KEY REFERENCES hannah_users(id) ON DELETE CASCADE,
        seq BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
      )`,
      `CREATE TABLE IF NOT EXISTS hannah_account_changes (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        namespace TEXT NOT NULL,
        seq BIGINT NOT NULL,
        changed_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, namespace)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_account_changes_seq ON hannah_account_changes (user_id, seq)",
    ],
  },
  {
    version: 43,
    name: "Your devices, handoff and requests between devices",
    // Each signed-in install registers itself (name, kind, platform, app
    // version, what it can do) and refreshes last_seen_at while it's open.
    // session_id is the hash of the session it signed in with, so signing a
    // device out from another one deletes exactly that session. The id is the
    // install's own random id, unique per account rather than globally: one
    // browser can sign in to two accounts.
    //
    // Requests between devices (a chat handed off, a link sent, "call Mum" sent
    // to the phone) are rows of kind 'request' in hannah_device_tasks, aimed at
    // one device or at any device with a capability. Additive; existing rows
    // get NULL in the new columns.
    statements: [
      `CREATE TABLE IF NOT EXISTS hannah_account_devices (
        user_id TEXT NOT NULL REFERENCES hannah_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        name TEXT NOT NULL,
        kind TEXT NOT NULL,
        platform TEXT,
        app_version TEXT,
        capabilities TEXT NOT NULL,
        session_id TEXT,
        created_at BIGINT NOT NULL,
        last_seen_at BIGINT NOT NULL,
        revoked_at BIGINT,
        PRIMARY KEY (user_id, id)
      )`,
      "CREATE INDEX IF NOT EXISTS hannah_account_devices_session ON hannah_account_devices (session_id)",
      "ALTER TABLE hannah_device_tasks ADD COLUMN target_device_id TEXT",
      "ALTER TABLE hannah_device_tasks ADD COLUMN target_capability TEXT",
      "ALTER TABLE hannah_device_tasks ADD COLUMN payload TEXT",
      "ALTER TABLE hannah_device_tasks ADD COLUMN result TEXT",
      "ALTER TABLE hannah_device_tasks ADD COLUMN claimed_by_device_id TEXT",
      "CREATE INDEX IF NOT EXISTS hannah_device_tasks_user_kind ON hannah_device_tasks (user_id, kind, status)",
    ],
  },
];

module.exports = { MIGRATIONS };
