-- Table: public.user_events

-- DROP TABLE IF EXISTS public.user_events;

CREATE TABLE IF NOT EXISTS public.user_events
(
    id serial NOT NULL,
    user_id integer,
    ipaddr character varying(100) COLLATE pg_catalog."default",
    user_agent character varying(1000) COLLATE pg_catalog."default",
    event_name character varying(100) COLLATE pg_catalog."default",
    description character varying(1000) COLLATE pg_catalog."default",
    created_at timestamp without time zone NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT user_events_pkey PRIMARY KEY (id),
    CONSTRAINT user_events_user_id_fkey FOREIGN KEY (user_id)
        REFERENCES public.users (id) MATCH SIMPLE
        ON UPDATE NO ACTION
        ON DELETE CASCADE
)

TABLESPACE pg_default;

ALTER TABLE IF EXISTS public.user_events
    OWNER to sense;
-- Index: user_events_event_name_idx

-- DROP INDEX IF EXISTS public.user_events_event_name_idx;

CREATE INDEX IF NOT EXISTS user_events_event_name_idx
    ON public.user_events USING btree
    (event_name COLLATE pg_catalog."default" ASC NULLS LAST)
;
-- Index: user_events_user_id_idx

-- DROP INDEX IF EXISTS public.user_events_user_id_idx;

CREATE INDEX IF NOT EXISTS user_events_user_id_idx
    ON public.user_events USING btree
    (user_id ASC NULLS LAST)
;