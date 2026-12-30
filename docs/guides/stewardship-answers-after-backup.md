# Before a restore: list the answers it loses

A restore puts the site back to the start of a backup. What Families
submitted after that is gone, although they saw "Your response was
submitted". Afterwards nothing on the site says which Families those were. So a
list of them is made before the restore:

- **`pk-restore run` on the site's own server makes it by itself.** Read
  [the next part](#the-list-that-pk-restore-makes), then go on with
  [After the restore](#after-the-restore).
- **Make it [by hand](#make-the-list-by-hand)** before step 4 of the
  [restore by hand](stewardship-backup-runbook.md#restore-for-real), and on the
  old server, if its database still works, before a restore onto a new one.
- **A restore drill** loses no answer and needs no list.

**After a failed update, first try to go on with it.** That loses no answer: on
a server with the updater `sudo parishkit-stewardship-update --resume`
([Go on with the change](stewardship-deployment-runbook.md#on-a-server-with-the-updater)),
elsewhere the same upgrade command again. A restore is the last way out.

## The list that `pk-restore` makes

Before it asks for the UUID, `pk-restore run` says how many Families submitted
since the backup began. Nothing has changed yet: to stop there, press Enter
without the UUID. Once the site is stopped, it saves the list, and its last
lines name the file:

```text
/root/answers-after-SET_NAME-START_OF_THE_RUN-XXXXXX.txt
```

- **What is in it:** a line per Family, with its Family DUID and the time of its
  newest answer, in UTC. No names. Answers given in Testing are left out. The
  end of [the next part](#make-the-list-by-hand) says what else is lost.
- **Who can read it:** only root. It is in no backup, and the run's log holds
  only its name and the number of Families. `sudo cat FILE` shows it: copy the
  lines from the terminal to where the office can have them.
- **No file:** no Family submitted since the backup, or the run said `no list
  can be made`, and why. To mend the cause first, stop at the question. If you
  type the UUID, it tries once more when the site is stopped, then goes on
  without the list, and nobody can make it any more. Its last lines say so, and
  "If the database can't be asked any more" [below](#make-the-list-by-hand)
  says what the office can still do.
- **`The set is loaded already`:** a run with `--from 7` goes on after the
  database was replaced. It names the earlier list, if there is one. **Do not
  make one by hand now:** the restored database would say that no answer is
  lost, which is wrong. The log of the run that loaded the set
  (`logs/restore-STAMP.log`) says whether answers were lost.
- **It says nothing about Families before the question,** and you gave no
  `--from 7` and no `--drill`: this `pk-restore` is older and makes no list.
  Stop there, and make it [by hand](#make-the-list-by-hand).
- **`could not look for lost answers again`:** the list is from just before the
  question, or there is no file if no Family had submitted then. Answers that
  came in after the time it names may be missing.
- **More than one file:** a repeated run never changes an earlier list. It names
  every list for the same backup, also one made by hand. If several hold a
  Family, it needs to submit only once.
- **If you give up the restore before its step 6 has loaded the set,** delete the
  file: the answers are still there. Once the set is loaded they are gone, so
  keep the file, whatever happens in steps 7 and 8. If a run stops in step 6,
  its last lines say whether the load committed. A run that is refused before
  the site is stopped deletes its own file.

## Make the list by hand

Only while the database is still the old one. Once a restore has loaded the set,
the same query says that no answer is lost, which is wrong.

You need the name of the set you will restore, such as `20270105T093312Z`. It is
the time that backup began, in UTC.

1. **See that no update runs or starts.** On a server with the updater, first do
   step 1 of [its section](stewardship-deployment-runbook.md#on-a-server-with-the-updater):
   it turns the timer off and waits for a running update. On every server,
   wait until `sudo docker ps` shows no container of this project (its name
   starts with the project's) with `-upgrade-`, `-rollback-` or `run` in its name.
2. **Open a root shell** on the server (`sudo -i`, then `bash`).
3. **Stop `web`,** or Families go on submitting answers that are not on the list.
   Visitors then see the maintenance page. Put the site's Compose file and
   project in place of `...` (`docker compose ls --all` shows both):

   ```sh
   docker compose ... stop web
   ```

4. **Make the list.** Put in the set's name, your `docker compose` and the
   database's name (`stewardship`, unless the deployment YAML sets another).
   This only reads:

   ```sh
   SET=YYYYMMDDTHHMMSSZ
   LIST=/root/answers-after-$SET-$(date +%H%M%S).txt
   (umask 077; docker compose ... exec -T postgres psql \
     --username pk_stewardship_operator --dbname DATABASE_NAME \
     -qAt -F ' ' -v ON_ERROR_STOP=1 \
     -c "BEGIN TRANSACTION READ ONLY" \
     -c "SELECT f.family_duid,
           to_char(max(s.submitted_at) AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')
             || ' UTC'
         FROM stewardship_submission s
         JOIN stewardship_family_campaign f ON f.id = s.family_id
         WHERE s.mode = 'live' AND s.submitted_at >= '$SET'::timestamptz
         GROUP BY f.family_duid
         ORDER BY max(s.submitted_at)" \
     -c "COMMIT" </dev/null >"$LIST") && echo "The list is made." && wc -l "$LIST"
   ```

   It is good only if it says `The list is made.` Then come the number of
   Families on it (0: no answer is lost) and the file's name, which you need
   again to delete it: write it down. Each line is a Family DUID and the time of
   that Family's newest answer, in UTC. Answers given in Testing are left out.
5. **Copy the list off the server:** `cat "$LIST"` shows it. Copy the lines from
   the terminal to where the office can have them. Then go on with the restore,
   and leave `web` stopped.

If you decide not to restore after all, and it was you who stopped `web`, start
it again with `docker compose ... up --detach --wait web`. If it was stopped
before, start nothing: go on with the update. If you turned the updater's timer
off, turn it on again as step 6 of its section says.

**If it prints an error,** there is no list yet. Delete the empty file it
left (`rm "$LIST"`), then:

- **`service "postgres" is not running`:** start only that,
  `docker compose ... up --detach --wait postgres`, and do step 4 again. But if
  PostgreSQL's files are lost or damaged, do not start it:
  [The database is gone, the server is not](stewardship-backup-runbook.md#the-database-is-gone-the-server-is-not).
- **`invalid input syntax`:** the set's name is not in `SET`.
- **`does not exist`, naming the database:** put in the right name.
- **`does not exist`, naming a table or a column:** look for a newer version of
  this page. The query uses only what every release since the first has had.

**If the database can't be asked any more,** no list can be made. The office can
then only ask all Families who answered after the backup's time, for example in
the bulletin, to look at their form and submit it again.

**Not on the list,** and lost too, is what the office did since the backup, such
as decisions on census changes, New Members, Ministry requests and pledges, and
codes sent again: ask the Administrators and Staff to do it again.

## After the restore

**First look whether the campaign is still live.** If an Administrator pressed
**Confirm Production** after the backup began, that is lost too: the site is in
Testing again, and its emails would go to the Testing recipient instead of the
Families. Once an Administrator has released the Restore review, open
**Campaign setup**, then **Go live**. If the campaign isn't scheduled or active
there, go live again before its first email is due.

Then the office does this.
First ask Staff which of these answers they entered themselves, from a paper form
or a phone call: the list doesn't say.

1. **Look up each DUID** in **Find a Family**, at the top of the Admin portal's
   menu, and choose the Family. If it isn't found, it may be new since the
   backup (try again after the next ParishSoft refresh) or no longer in the
   campaign (look in ParishSoft).
2. **Look at the Family's Timeline.** If it shows a submission at the listed
   time, that answer was still in the backup, and nothing is to be done. The
   Timeline is in your computer's time zone, the list in UTC.
3. **If Staff entered the answer,** enter it again with **Open form**.
4. **Otherwise ask the Family to submit again.** Its code and its link are the
   same as before, unless it got its first one after the backup: then give it the
   code that the site shows now. The Family has to enter again what was lost. A
   confirmation email doesn't mean that the answer is still there.
5. If the campaign has ended meanwhile, Families can't sign in any more. An
   Administrator, or Staff who may see Family codes, can then use **Open form**
   with the Family on the phone.
6. **Delete the list,** on the server and every copy, once all are settled.

Whether a Family submits again is up to the Family. Until it does, the site has
its earlier answer, or none.
