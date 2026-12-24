-- An address confirmed while the gate add-on was registered but not loaded.
-- The confirmation itself always stands: the person proved their mailbox.
-- The add-on's hook (Gate.on_email_verified) runs only at that moment, so
-- without a record of it the hook was never run again. Set by the stand-in gate in the
-- confirmation's own transaction; the nightly job asks the add-on once it
-- loads, and clears it. NULL: nothing owed, the truth of every older row.
-- Written on the admin connection only; the app role has no grant to
-- update it, so it cannot clear one.
ALTER TABLE users ADD COLUMN IF NOT EXISTS verify_hook_owed_at TIMESTAMPTZ;
