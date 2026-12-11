ALTER TABLE plots ADD COLUMN IF NOT EXISTS zone TEXT NOT NULL DEFAULT 'clinical';

CREATE TABLE IF NOT EXISTS chat_zones (
  owner_sub           TEXT NOT NULL,
  owui_chat_id        TEXT NOT NULL,
  zone                TEXT NOT NULL,
  created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (owner_sub, owui_chat_id)
);
