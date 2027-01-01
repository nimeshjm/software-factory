-- PR head commit SHA recorded at dispatch time for reviewer runs so webhook debounce
-- and preflight recovery can distinguish a new commit from a duplicate event on the same head.
ALTER TABLE runs ADD COLUMN head_sha TEXT;
