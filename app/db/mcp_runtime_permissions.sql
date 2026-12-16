-- Trusted DBA operation for the dedicated, freshly created login role.
-- Review existing ACLs and policies first. Never run as the MCP role.
-- Caller owns the transaction; do not include a password in this file.
DO $$
BEGIN
    IF current_user = 'telaryn_mcp_runtime'
       OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'telaryn_mcp_runtime'
                       AND rolcanlogin AND NOT rolsuper AND NOT rolcreaterole
                       AND NOT rolcreatedb AND NOT rolreplication AND NOT rolbypassrls)
       OR EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
                  WHERE r.rolname = 'telaryn_mcp_runtime')
       OR has_schema_privilege('telaryn_mcp_runtime', 'public', 'CREATE')
       OR has_database_privilege('telaryn_mcp_runtime', current_database(), 'CREATE')
       OR EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = 'auth_sessions')
       OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname = 'public' AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = 'telaryn_mcp_runtime'))
    THEN RAISE EXCEPTION 'Unsafe initial MCP database permissions or session policies';
    END IF;
END $$;

GRANT USAGE ON SCHEMA public TO telaryn_mcp_runtime;
GRANT SELECT ON public.alembic_version, public.users, public.workspaces,
    public.workspace_memberships, public.projects, public.tickets,
    public.acceptance_criteria, public.subtasks, public.ticket_activity_events,
    public.ticket_status_events, public.ticket_update_entries TO telaryn_mcp_runtime;
-- The unchanged UPDATE is the existing subject serialization lock.
GRANT UPDATE (updated_at) ON public.users TO telaryn_mcp_runtime;

GRANT SELECT, INSERT ON public.auth_sessions TO telaryn_mcp_runtime;
-- PostgreSQL SELECT FOR UPDATE requires UPDATE privilege on at least one column.
GRANT UPDATE (revoked_at) ON public.auth_sessions TO telaryn_mcp_runtime;
ALTER TABLE public.auth_sessions ENABLE ROW LEVEL SECURITY;
-- Preserve existing application access for other roles. The restrictive policy
-- is ANDed with permissive policies, including any later permissive policies.
CREATE POLICY telaryn_existing_session_access ON public.auth_sessions
    AS PERMISSIVE FOR ALL TO PUBLIC USING (true) WITH CHECK (true);
CREATE POLICY telaryn_mcp_session_boundary ON public.auth_sessions
    AS RESTRICTIVE FOR ALL TO telaryn_mcp_runtime
    USING (token_hash ~ '^mcp:[A-Za-z0-9_-]{43}$')
    WITH CHECK (token_hash ~ '^mcp:[A-Za-z0-9_-]{43}$'
                AND workspace_id IS NOT NULL
                AND expires_at > created_at
                AND expires_at <= created_at + interval '10 minutes'
                AND created_at <= CURRENT_TIMESTAMP + interval '5 seconds');

GRANT SELECT, INSERT, DELETE ON public.mcp_authorization_codes, public.mcp_consents,
    public.mcp_grants, public.mcp_code_grants, public.mcp_login_handoffs TO telaryn_mcp_runtime;
GRANT UPDATE (consumed_at, revoked_at) ON public.mcp_authorization_codes TO telaryn_mcp_runtime;
GRANT UPDATE (status, decided_at, approved_workspace_id) ON public.mcp_consents TO telaryn_mcp_runtime;
GRANT UPDATE (revoked_at) ON public.mcp_grants TO telaryn_mcp_runtime;
GRANT SELECT ON public.mcp_login_handoff_limit, public.mcp_maintenance_state TO telaryn_mcp_runtime;
GRANT UPDATE (id) ON public.mcp_login_handoff_limit TO telaryn_mcp_runtime;
GRANT UPDATE (next_due_at, last_user_id) ON public.mcp_maintenance_state TO telaryn_mcp_runtime;
-- INSERT RETURNING id requires SELECT on id only. No audit deletion or alteration.
GRANT INSERT ON public.mcp_security_events TO telaryn_mcp_runtime;
GRANT SELECT (id) ON public.mcp_security_events TO telaryn_mcp_runtime;
GRANT USAGE ON SEQUENCE public.auth_sessions_id_seq, public.mcp_authorization_codes_id_seq,
    public.mcp_consents_id_seq, public.mcp_grants_id_seq, public.mcp_login_handoffs_id_seq,
    public.mcp_security_events_id_seq TO telaryn_mcp_runtime;

-- Effective privileges include PUBLIC/inherited grants: reject unexpected access.
DO $$
DECLARE t record;
BEGIN
    FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        IF t.tablename NOT IN ('users', 'auth_sessions', 'mcp_authorization_codes',
            'mcp_consents', 'mcp_grants', 'mcp_code_grants', 'mcp_login_handoffs',
            'mcp_login_handoff_limit', 'mcp_maintenance_state', 'mcp_security_events')
            AND (has_table_privilege('telaryn_mcp_runtime', format('public.%I', t.tablename), 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
              OR has_any_column_privilege('telaryn_mcp_runtime', format('public.%I', t.tablename), 'INSERT,UPDATE'))
        THEN RAISE EXCEPTION 'Unexpected MCP content write permissions';
        END IF;
        IF t.tablename NOT IN ('alembic_version', 'users', 'workspaces', 'workspace_memberships',
            'projects', 'tickets', 'acceptance_criteria', 'subtasks', 'ticket_activity_events',
            'ticket_status_events', 'ticket_update_entries', 'auth_sessions',
            'mcp_authorization_codes', 'mcp_consents', 'mcp_grants', 'mcp_code_grants',
            'mcp_login_handoffs', 'mcp_login_handoff_limit', 'mcp_maintenance_state',
            'mcp_security_events')
            AND has_any_column_privilege('telaryn_mcp_runtime', format('public.%I', t.tablename), 'SELECT')
        THEN RAISE EXCEPTION 'Unexpected MCP table read permissions';
        END IF;
    END LOOP;
    IF has_any_column_privilege('telaryn_mcp_runtime', 'public.mcp_security_events', 'UPDATE')
       OR has_table_privilege('telaryn_mcp_runtime', 'public.mcp_security_events', 'DELETE,TRUNCATE')
       OR has_column_privilege('telaryn_mcp_runtime', 'public.users', 'password_hash', 'UPDATE')
       OR has_column_privilege('telaryn_mcp_runtime', 'public.users', 'account_status', 'UPDATE')
       OR has_column_privilege('telaryn_mcp_runtime', 'public.auth_sessions', 'token_hash', 'UPDATE')
       OR has_table_privilege('telaryn_mcp_runtime', 'public.auth_sessions', 'DELETE,TRUNCATE')
    THEN RAISE EXCEPTION 'Unexpected MCP authentication or audit privileges';
    END IF;
END $$;
