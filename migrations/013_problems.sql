-- Ratio schema v13: problem-question practice (FEATURE_PROBLEMS)
CREATE TABLE IF NOT EXISTS problems (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id     BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    subject     TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL,
    time_limit_minutes INT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS problems_user_idx ON problems(user_id);

CREATE TABLE IF NOT EXISTS problem_issues (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    problem_id  BIGINT NOT NULL REFERENCES problems(id) ON DELETE CASCADE,
    label       TEXT NOT NULL,
    linked_kind TEXT NOT NULL,   -- 'case' | 'rule'
    linked_id   BIGINT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'ai',  -- 'ai' | 'user'
    active      BOOLEAN NOT NULL DEFAULT TRUE
);
CREATE INDEX IF NOT EXISTS problem_issues_problem_idx ON problem_issues(problem_id);

CREATE TABLE IF NOT EXISTS problem_attempts (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    problem_id    BIGINT NOT NULL REFERENCES problems(id) ON DELETE CASCADE,
    answer_text   TEXT NOT NULL DEFAULT '',
    ai_result_json JSONB,
    overrides_json  JSONB,
    fallback      BOOLEAN NOT NULL DEFAULT FALSE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS problem_attempts_problem_idx ON problem_attempts(problem_id);
