CREATE TABLE conversation_bindings (
    conversation_id BIGINT UNSIGNED PRIMARY KEY,
    owner VARCHAR(64) NOT NULL,
    revision_id CHAR(36) NOT NULL,
    digest CHAR(64) NOT NULL,
    build CHAR(64) NOT NULL,
    checkpoint_format VARCHAR(32) NOT NULL,
    volume_id CHAR(36) NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
