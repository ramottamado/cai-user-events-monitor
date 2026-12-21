-- Table: public.users

-- DROP TABLE IF EXISTS public.users;

CREATE TABLE IF NOT EXISTS public.users
(
    id serial NOT NULL,
    username character varying(100) COLLATE pg_catalog."default" NOT NULL,
    creator_id integer,
    email character varying(200) COLLATE pg_catalog."default",
    password character(60) COLLATE pg_catalog."default",
    type user_type NOT NULL DEFAULT 'user'::user_type,
    api_key character(32) COLLATE pg_catalog."default",
    name character varying(100) COLLATE pg_catalog."default",
    location character varying(100) COLLATE pg_catalog."default",
    bio text COLLATE pg_catalog."default",
    public_email character varying(200) COLLATE pg_catalog."default",
    gravatar_email character varying(200) COLLATE pg_catalog."default",
    gravatar character(32) COLLATE pg_catalog."default",
    website character varying(255) COLLATE pg_catalog."default",
    company character varying(255) COLLATE pg_catalog."default",
    hireable boolean NOT NULL DEFAULT false,
    last_login_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC'::text),
    admin boolean NOT NULL DEFAULT false,
    github character varying(255) COLLATE pg_catalog."default",
    linkedin character varying(255) COLLATE pg_catalog."default",
    twitter character varying(255) COLLATE pg_catalog."default",
    facebook character varying(255) COLLATE pg_catalog."default",
    invite_id integer,
    credit_card_last4 character(4) COLLATE pg_catalog."default",
    stripe_customer_id character varying(100) COLLATE pg_catalog."default",
    last_usage_billing_at timestamp without time zone,
    plan character varying(100) COLLATE pg_catalog."default" NOT NULL DEFAULT 'free'::character varying,
    stripe_subscription_id character varying(100) COLLATE pg_catalog."default",
    stripe_card_id character varying(100) COLLATE pg_catalog."default",
    trial_started_at timestamp without time zone,
    github_pubkey_id integer,
    github_oauth_token text COLLATE pg_catalog."default",
    github_oauth_completed boolean,
    usage_credits numeric(10,5) DEFAULT 0.00,
    outstanding_balance numeric(10,5) DEFAULT 0.00,
    email_jobs boolean NOT NULL DEFAULT true,
    email_follows boolean NOT NULL DEFAULT true,
    email_mentions boolean NOT NULL DEFAULT true,
    email_comments boolean NOT NULL DEFAULT true,
    email_stars boolean NOT NULL DEFAULT false,
    email_bills boolean NOT NULL DEFAULT true,
    email_news boolean NOT NULL DEFAULT true,
    billing_email character varying(100) COLLATE pg_catalog."default",
    phone character varying(100) COLLATE pg_catalog."default",
    onboarding_complete boolean NOT NULL DEFAULT false,
    onboarding_step integer NOT NULL DEFAULT 0,
    org_trial_started_at timestamp without time zone,
    usage_cap numeric(10,5) DEFAULT NULL::numeric,
    custom_payment boolean NOT NULL DEFAULT false,
    override_workbench_memory integer,
    override_workbench_cores integer,
    override_private_projects integer,
    override_total_projects integer,
    override_max_console_cores integer,
    override_max_total_cores integer,
    override_max_usage_spend integer,
    override_schedule boolean,
    override_models boolean,
    stripe_status character varying(100) COLLATE pg_catalog."default",
    last_context_id integer,
    banned boolean NOT NULL DEFAULT false,
    deactivated boolean NOT NULL DEFAULT false,
    last_seen_at timestamp with time zone,
    hadoop_username character varying(32) COLLATE pg_catalog."default",
    username_hash character varying(64) COLLATE pg_catalog."default",
    last_logout_at_tz timestamp with time zone,
    namespace character varying(200) COLLATE pg_catalog."default" NOT NULL,
    password_updated_at timestamp with time zone DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC'::text),
    ldap_dn character varying(200) COLLATE pg_catalog."default",
    business_user boolean NOT NULL DEFAULT false,
    environment text COLLATE pg_catalog."default" NOT NULL DEFAULT '{}'::text,
    api_key_hash text COLLATE pg_catalog."default",
    api_key_expiry_date timestamp without time zone,
    machine_user boolean DEFAULT false,
    api_key_comments text COLLATE pg_catalog."default",
    observability_user boolean DEFAULT false,
    crn character varying(200) COLLATE pg_catalog."default",
    CONSTRAINT users_pkey PRIMARY KEY (id),
    CONSTRAINT users_username_key UNIQUE (username),
    CONSTRAINT users_creator_id_fkey FOREIGN KEY (creator_id)
        REFERENCES public.users (id) MATCH SIMPLE
        ON UPDATE NO ACTION
        ON DELETE SET NULL,
    CONSTRAINT users_invite_id_fkey FOREIGN KEY (invite_id)
        REFERENCES public.invitations (id) MATCH SIMPLE
        ON UPDATE NO ACTION
        ON DELETE NO ACTION
)

TABLESPACE pg_default;

ALTER TABLE IF EXISTS public.users
    OWNER to sense;
-- Index: email_lower

-- DROP INDEX IF EXISTS public.email_lower;

CREATE INDEX IF NOT EXISTS email_lower
    ON public.users USING btree
    (lower(email::text) COLLATE pg_catalog."default" ASC NULLS LAST)
;
-- Index: username_lower

-- DROP INDEX IF EXISTS public.username_lower;

CREATE INDEX IF NOT EXISTS username_lower
    ON public.users USING btree
    (lower(username::text) COLLATE pg_catalog."default" ASC NULLS LAST)
;
-- Index: users_api_key_idx

-- DROP INDEX IF EXISTS public.users_api_key_idx;

CREATE INDEX IF NOT EXISTS users_api_key_idx
    ON public.users USING btree
    (api_key COLLATE pg_catalog."default" ASC NULLS LAST)
;
-- Index: users_email_idx

-- DROP INDEX IF EXISTS public.users_email_idx;

CREATE INDEX IF NOT EXISTS users_email_idx
    ON public.users USING btree
    (email COLLATE pg_catalog."default" ASC NULLS LAST)
;
-- Index: users_username_email_idx

-- DROP INDEX IF EXISTS public.users_username_email_idx;

CREATE INDEX IF NOT EXISTS users_username_email_idx
    ON public.users USING btree
    (username COLLATE pg_catalog."default" ASC NULLS LAST, email COLLATE pg_catalog."default" ASC NULLS LAST)
;
-- Index: users_username_idx

-- DROP INDEX IF EXISTS public.users_username_idx;

CREATE INDEX IF NOT EXISTS users_username_idx
    ON public.users USING btree
    (username COLLATE pg_catalog."default" ASC NULLS LAST)
;