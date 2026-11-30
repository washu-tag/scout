CREATE TABLE IF NOT EXISTS upload_choices (
  owner_sub           TEXT NOT NULL,
  owui_chat_id        TEXT NOT NULL,
  content_sha256      TEXT NOT NULL,
  id_column           TEXT NOT NULL,
  id_header           TEXT,
  updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (owner_sub, owui_chat_id, content_sha256)
);
