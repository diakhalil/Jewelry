-- SheCraft assistant conversation persistence. Run against the configured app database.
CREATE TABLE IF NOT EXISTS assistant_conversation (
  owner_type ENUM('guest', 'customer', 'designer') NOT NULL,
  owner_id VARCHAR(64) NOT NULL,
  conversation_id VARCHAR(128) NOT NULL,
  title VARCHAR(160) NOT NULL DEFAULT 'New conversation',
  renamed BOOLEAN NOT NULL DEFAULT FALSE,
  messages JSON NOT NULL,
  agent_history JSON NOT NULL,
  current_design JSON NULL,
  requirements_brief JSON NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (owner_type, owner_id, conversation_id),
  KEY idx_assistant_conversation_owner_updated (owner_type, owner_id, updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
