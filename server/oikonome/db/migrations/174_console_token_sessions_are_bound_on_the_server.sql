-- A console session opened with the operator token ends when the token is
-- rotated. The binding between the two never rides inside the cookie: a
-- keyed digest of the token there would hand anyone holding one cookie a
-- way to test guesses at the token offline. The binding lives on the
-- session row and the cookie is random bytes with no relation to
-- the token. A row with no binding is ended like a rotated one.
-- Re-runnable.

ALTER TABLE admin_sessions ADD COLUMN IF NOT EXISTS token_fp TEXT;
