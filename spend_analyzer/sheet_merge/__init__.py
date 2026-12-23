"""The three-way merge between uploaded Google Sheets and the app's budget edits.

Pure: rows in, a ``SyncPlan`` out (``merge.plan``); ``tools/sheet_sync.py`` reads and
writes the files. "Base" is the last value both sides agreed on for a cell. A Sheet change
the app has not made becomes a budget intent (pull). An app change the Sheet has not made
becomes an outbox line (push) for another tool to apply.

``edits.jsonl`` is the sheet's whole diff against the upload, re-derived every
run. Silence in it is not proof that a cell shows its uploaded value: the miner
can fail to name a row's transaction, and Drive can prune the upload it diffs
against. So a row with a skipped edit is left alone on both sides, and a cell
counts as put back to the upload only when the sheet's snapshot shows it. Base
advances on a pull and when both sides already agree; a push leaves base
alone. The next mine then either shows the write (both sides agree, base
advances) or still shows the upload (the write missed, so it is pushed again).
A cell the household puts back to the upload disagrees with base and is pulled.

Rows typed into a sheet by hand become adjustments. The intent log itself says
which ones were imported, so a row corrected or deleted later replaces or revokes
its adjustment, and one the household revoked in the app stays revoked.
"""
