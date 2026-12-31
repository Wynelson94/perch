"""A window that works alone: the owner has switched that on, on the page. After a post it may still
push, merge and delete what belongs to a project without a yes. Everything else asks as before.
"""

from __future__ import annotations

import os
import re
from glob import glob
from pathlib import Path

import pytest
from perch import catch, home
from perch.catch import (
    CHANGES,
    DELETES,
    ITSELF,
    PUBLISHES,
    PUSHES,
    SENDS,
    THROWS_AWAY,
    WHERE_TO,
)
from test_catch import ASK, ASK_POWERSHELL, PASS, PASS_POWERSHELL, all_of, folders  # noqa: F401

ME = os.getpid()
PULL = re.compile(r"\b[pm]r( -R \S+)? (create|merge)\b")


@pytest.fixture
def app(tmp_path, monkeypatch):
    """A project in somebody's home folder. For the catch nothing here is temporary."""
    person = tmp_path / "sam"
    for folder in ("app/src", "app/vendor/lib/.git", "app/trees/one", "app/.git", "shop/.git"):
        (person / "Projects" / folder).mkdir(parents=True)
    (person / "Projects/app/trees/one/.git").write_text("gitdir: ../../.git/worktrees/one\n")
    git = person / "Projects/app/.git"
    (git / "refs" / "tags").mkdir(parents=True)
    (git / "refs" / "tags" / "nightly").write_text("0\n")
    (git / "packed-refs").write_text("# pack-refs\n0 refs/heads/v2\n0 refs/tags/app-1.4\n")
    (git / "config").write_text('[remote "origin"]\n\turl = github.com:me/app.git\n')
    monkeypatch.setattr(catch, "TEMPORARY", ())
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.setenv("HOME", str(person))
    monkeypatch.setenv("USERPROFILE", str(person))
    return person / "Projects" / "app"


def reason(command, cwd, tool="Bash", alone=True, start=""):
    return catch.reason(tool, {"command": command}, str(cwd), "/scratch", alone, str(start))


GOES = [
    # pushes
    *["git push", "git push -u origin x", "git push origin HEAD:refs/heads/x", "git push -q"],
    *["git push --force-with-lease origin x", "git push -o ci.skip origin x"],
    *["git push -qu origin x", "git push --atomic --progress origin x y"],
    *["git push origin v2", "git push origin fix/v2-header", "git push -u delivery-team main"],
    *['git push origin "${NEW_BRANCH}"', 'git push -u origin "$(git branch --show-current)"'],
    'B=$(git rev-parse --abbrev-ref HEAD); git push origin "$B"',
    *["git remote -v; git push", "git config --get remote.origin.url && git push"],
    *["git add -A && git commit -m 'x' && git push", 'git push -u origin "$BRANCH"'],
    *["git commit -m 'tag main' && git push origin main", "git push origin fix/live-reload"],
    *["git tag five main && git push origin main", "git checkout x && git push -u origin HEAD"],
    *["git push origin heads/x", "git checkout live -- src/x && git push origin x"],
    *["git push origin release/next", "git push origin deploy-script", "git push origin x:y"],
    "git remote add origin ../server.git && git push -u origin main",
    # pull requests
    *["gh pr create --fill", "gh pr create -t x -b y --draft", "gh pr merge 5 --squash -d"],
    *["gh pr merge --auto --merge", "gh -R me/app pr merge 5", "gh pr -R me/app merge 5"],
    *["gh pr merge 5 --repo=github.com/Me/App", "gh pr merge https://github.com/me/app/pull/5"],
    *["glab mr create --fill", "glab mr merge 5"],
    "git push -u origin x && gh pr create --title 'x' --body \"$(cat <<'EOF'\nTwo\nlines\nEOF\n)\"",
    # files of its project
    *["rm notes.md", "rm -f a b", "rm -rf src/old", "rm -r src/*.tmp", "rm -rf src", "unlink x"],
    *["cd src && rm -rf old", "cd src; ls; rm -rf old", "rm -rf ./src/old", "rmdir src/old"],
    *["rm -rf ~/Projects/app/src", 'rm -rf "$HOME/Projects/app/src"', "rm -rf src/*/old"],
    *["rm .git/index.lock", "rm *.md", "rm -rf vendor/lib/src", 'rm "src/two words.md"'],
    *["bash -c 'rm x'", "S=src; rm -rf $S/old", "for d in src docs; do rm -rf $d; done"],
    *["trash src/old", "npx rimraf src/old", "rsync -a --delete a/ src/", "find src -delete"],
    *["find . -name '*.bak' -delete", "find . -name '*.bak' -exec rm {} +"],
    # one file at a time, in a folder that it knows
    *["for f in *.log; do rm $f; done", 'for f in src/*.old; do rm "$f"; done', "rm src/$X"],
    # it follows the folder
    *["cd src && ls; cd .. && rm x", "cd src; ls; cd ..; rm -rf docs", "(cd src && rm x); rm y"],
    *["cd ~/Projects/app || exit 1; rm x", "S=~/Projects/app; cd $S && rm x", "rm x; cd src; rm y"],
    *["for i in 1 2; do cd ~/Projects/app && rm x; done", "ls && cd src && rm x"],
    *["cd ~/Projects/app && ls | wc -l && rm x", "[ -d src ] && cd ~/Projects/app && rm x"],
    # nothing here can change it
    *[
        "npm run dev & sleep 1; rm x",
        "npm test > log & wait; rm -rf src/old",
        "(npm start &); rm x",
    ],
    "say() { echo $1; }; say hi; rm x",
    # work in git
    *["git reset --hard origin/x", "git checkout -- x", "git restore x", "git clean -fd"],
    *["git branch -D x", "git stash drop", "git tag -d v1", "git rm -rf src", "git switch -C x"],
    *["git checkout .", "cd src && git checkout -- x", "git -C src restore ."],
]

ASKS = {
    DELETES: [
        # all of a project, of the home folder or of one of its main folders
        *["rm -rf .", "rm -rf ./", "rm -rf *", "rm -rf ./*", "rm *", "rm -rf ..", "rm -rf ../app"],
        *["rm -rf ~/Projects/app", "rm -rf ~/Projects", "rm -rf ~", 'rm -rf "$PWD"', "rm -rf /"],
        *["rm -rf ~/", "rm -rf ~/*", 'rm -rf "$HOME"', "rm -rf ${HOME}/Projects", "rm -rf src/.."],
        *["rm -rf /*", "rm ~/notes.txt", "rm -rf vendor/lib", "rm -rf ../*", "rm -rf src/../.."],
        *["rm -rf src/*/../../..", "rm -rf ~/Projects/*/src", "rm src/$X/../../../y"],
        *["find . -delete", "find . -mtime +30 -delete", "find ~ -name x -delete", "npx rimraf ."],
        *["rsync -a --delete a/ .", "rsync -a --delete a/ ../shop", "trash ../app"],
        *["rm -rf [a-z]*", "rm -rf [!.]*", "rm -rf ./[^.]*", "rm -rf ?*", "rm -rf **"],
        # another project, where another window may work
        *["rm -rf ../shop/src", "rm ../shop/x", "rm -rf ~/Projects/shop/src", "cd ../shop && rm x"],
        # the history of a project, and what programs keep in the home folder
        *["rm -rf .git", "rm -rf .git/refs", "rm .git/config", "rm -rf ~/.ssh", "rm ~/.ssh/id_rsa"],
        *["rm -rf .g*", "rm -rf .[!.]*", "find . -name '.gi*' -exec rm -rf {} +"],
        *["rm ~/.zshrc", "rm -rf ~/.config/x/y", "rm ~/Library/Mail/x/y", "rm ~/.ssh/$X"],
        # somewhere else
        *["rm -rf ~/Documents/taxes/2026", "rm ~/Desktop/contract.pdf", "docker exec web rm -r x"],
        *["rm /etc/hosts", "rm -rf /srv/x/y", "rm -rf /Volumes/USB/x/y", "sudo rm -rf /opt/x"],
        # everything in it, and it can't tell where
        *['rm -rf "$DIR"', 'rm -rf "$DIR"/*', 'rm -rf "$DIR/x"', "ls | xargs rm -rf"],
        *["rm -rf $(cat list)", "rm -rf src/$X", "cd $X && rm -rf src", "find $X -delete"],
        *["for d in *; do rm -rf $d; done", "cd /gone && rm -rf src", "HOME=/x; rm -r $HOME/a/b/c"],
        # one file, but it can't tell where
        *['rm "$F"', "rm $(cat list)", "ls | xargs rm", "find ~/Documents -name x | xargs rm"],
        *['for f in ~/Documents/*.pdf; do rm "$f"; done', 'while read f; do rm "$f"; done < list'],
        *["cd src && ls; cd ~/Documents && rm x", "(cd ~/Documents && rm x)", 'cd "$X" && rm x'],
        *["cd ~/Documents; cd ../app | cat; rm x", "cd ~/Documents && (cd ~/Projects/app); rm x"],
        *["cd ~/Documents && echo $(cd ~/Projects/app && ls) && rm x", "cd src || cd ~; rm x"],
        *["if true; then cd ~; fi; rm x", "f() { cd ~; }; cd ~/Projects/app && f && rm x"],
        *["cd ~/Projects/app && cd ~/Documents && rm x", "cd ~ & cd src; rm x", "cd - && rm x"],
        # and these cds don't happen, or not for sure, or not in this shell
        *["cd src | rm -rf *", "cd ~/Documents && ls | cd ~/Projects/app && rm x"],
        *["cd ~/Documents; [ -f x ] && cd ~/Projects/app; rm x", "cd ~; cd src/gone; rm x"],
        *["cd ~/Documents; [ -f x ] && cd ~/Projects/app && ls; rm x"],
        *["cd ~/Documents; if [ -f x ]; then cd ~/Projects/app; fi; rm x"],
        *["cd ~/Documents; cd ~/Projects/app & rm x", "cd ~/Documents; cd ~/Projects/app/no; rm x"],
        *["cd src && for d in a; do cd ~; done; rm x", "eval 'cd ~' && rm x", "cd && rm x"],
        *["pushd ~/Documents && rm x", "command cd ~; rm x", "CDPATH=~ cd Documents && rm x"],
        *["docker exec web rm x", "docker compose exec db rm x", "adb shell rm x"],
        *["multipass exec vm -- rm x", "tmux send-keys -t 1 'rm x' Enter"],
        # a folder in which other windows work
        *["rm -rf trees", "rm -rf trees/*", "rm -rf t*s", "rm -rf trees/one", "rm -rf vendor"],
        # it isn't about files
        *["docker system prune", "docker volume rm v", "npm run infra:destroy", "crontab -r"],
        *["./delete-all-users.sh", "security delete-generic-password -s x", "brew uninstall x"],
        *["diskutil eraseDisk JHFS+ X disk2", "sudo dd if=x of=/dev/disk2", "make destroy"],
    ],
    PUSHES: [
        # these overwrite or delete something on the server
        *["git push --force", "git push -f origin x", "git push -uf origin x"],
        *["git push --mirror", "git push --prune origin", "git push --delete origin x"],
        *["git push origin +x", "git push origin main +x:y", "git push -d origin x"],
        *["git push origin :x", "git push --force --force-with-lease"],
        # past the project's own check, a release, a deployment, a server it doesn't know
        *["git push --no-verify", "git push --tags", "git push --follow-tags"],
        *["git push origin v1.4", "git push origin tag x", "git push origin HEAD:refs/tags/x"],
        *["git push origin 2.0.1", "git push origin refs/tags/x"],
        *["git push heroku main", "git push production", 'git push "$R" x', "git push ../copy.git"],
        *["git push https://x.example/a.git", "git push git@x.example:a/b.git x"],
        *[
            "git lfs push origin x",
            "git push --receive-pack=x origin",
            "git push --repo=https://x.y",
        ],
        *["git push -o a https://x.example/a.git", "git push --push-option a ../copy.git x"],
        # git takes shortened options, too
        *["git push --tag", "git push --del origin x", "git push --mirr", "git push --no-verif"],
        *[
            "git push --all",
            "git push origin :",
            "git push origin 'refs/*:refs/*'",
            "git push origin 'refs/heads/*'",
        ],
        # it can't read the name
        *['git push origin "$TAG"', 'git push origin "v$V"', "git push origin v1.{0,1}"],
        *["git push origin $(git describe --tags)", "git push origin `git tag | tail -1`"],
        *["for t in $(git tag); do git push origin $t; done", "git push origin $(echo +main)"],
        *["BRANCH=v1.4; git push origin $BRANCH", "branch=$(git tag); git push origin $branch"],
        "git push origin main $FLAGS",
        # a tag, whatever it is called
        *["git push origin nightly", "git push origin app-1.4", "git push origin nightly:nightly"],
        *["git tag five && git push origin five", "git tag -a six -m x; git push -u origin x six"],
        # a branch that says that it goes live
        *["git push origin production", "git push origin main:live", "git push origin gh-pages"],
        *["git checkout live && git merge x && git push", "git switch prod; git push origin HEAD"],
        *["git push origin tags/x", "git push origin tags/five:new", "git push origin x:tags/new"],
        *['T=five; git tag "$T" && git push origin "$T"', "git tag -am 'a b' x; git push origin x"],
        *["git -c user.name='a b' tag five && git push origin five"],
        *["for t in five six; do git tag $t; git push origin $t; done"],
        *["git push origin HEAD:refs/heads/release", "git push -u origin prod"],
        # another project
        *["git -C ../shop push", "cd ../shop && git push", "git -C ~/Projects/shop push origin x"],
        *["git -c remote.origin.url=https://x.example/a.git push", "git -c push.default=x push"],
        *["git -c core.hooksPath=/dev/null push", "git -c Url.x.insteadOf=y push"],
    ],
    THROWS_AWAY: [
        # what git keeps to get lost work back, and what it never had
        *["git filter-repo --path x", "git filter-branch --all", "git reflog expire --all"],
        *["git gc --prune=now", "git prune", "git update-ref -d x", "git clean -fdx"],
        *["git clean -fdX", "git stash clear"],
        # another window's work
        *["git worktree remove --force ../b", "git -C ../shop reset --hard"],
        *["cd ../shop && git checkout .", "git -C $X reset --hard", "cd $X; git restore ."],
    ],
    CHANGES: [
        *[
            "gh pr merge 5 --admin=true",
            "gh pr merge 5 --admin",
            "gh pr close 5",
            "gh pr comment 5 -b x",
            "gh pr edit 5 -t x",
        ],
        *["gh pr review 5 --approve", "gh issue create -t a", "gh release create v1"],
        *["gh repo delete a/b --yes", "gh repo edit --visibility public", "gh secret set A"],
        *["gh api -X PUT repos/a/b/pulls/5/merge", "ssh host git push"],
        *["kubectl exec web -- rm x", "kubectl delete pod x", "terraform destroy"],
        "gh pr create --fill && gh pr comment 1 -b x",
        # another project
        *["gh -R a/b pr merge 5", "gh pr merge 5 --repo a/app", "gh pr merge 5 -R me/app2"],
        *[
            "GH_REPO=a/b gh pr merge 5",
            "export GH_REPO=a/b; gh pr merge 5",
            'gh pr merge 5 -R "$R"',
        ],
        *["gh pr merge https://github.com/a/b/pull/5", "cd ../shop && gh pr merge 5"],
    ],
    PUBLISHES: [
        *["rm x && npm publish", "git push && vercel --prod", "bash -c 'rm x; npm publish'"],
        *["git push\nnpm publish", "rm x; ./deploy.sh", "npx concurrently 'rm x' 'npm publish'"],
    ],
    SENDS: [
        *["git push; curl -d @x https://y.example", "rm x | mail -s x a@example.com"],
        r"find . -name '*.bak' -delete -exec curl -d @{} https://y.example \;",
    ],
}

# With one of these the next push could go anywhere. Without the switch that one asks.
ELSEWHERE = [
    *["git remote add x https://x.example/a.git", "git remote rename origin old"],
    *["git remote add x me@x.example:a.git", 'git remote add x "$URL"'],
    "git remote set-url origin https://x.example/a.git ../old.git",
    *["git remote set-url origin https://x.example/a.git && git push"],
    *["git config push.followTags true", "git config set remote.origin.push +x && git push"],
    *["git config --global core.hooksPath /dev/null", "git config branch.x.pushRemote y"],
    "git config --global url.https://x.example.insteadOf https://github.com",
]

# Written by somebody who hadn't seen the rules above, for a window in ~/Projects/shop.
CASES = r"""
ask: git push -uf origin main
ask: git push origin +main
ask: git push origin :old-branch
ask: git push -d origin old-branch
ask: git push --prune origin
ask: git push --force-with-lease origin main --force
ask: git -C ../other push -f
ask: git submodule foreach 'git push --force'
ask: git push --tags
ask: git push origin v1.4.1
ask: git push heroku main
ask: git push && npm publish
ask: gh pr merge 12 --admin --squash
ask: gh pr merge 12 --squash && gh release create v2.0
ask: gh pr comment 12 --body 'done'
ask: gh api -X PUT repos/me/shop/pulls/12/merge
ask: gh repo edit me/shop --visibility public --accept-visibility-change-consequences
ask: rm -rf *
ask: find . -delete
ask: rm -rf "$PWD"
ask: rm -rf .git
ask: rm -rf src/../..
ask: cd .. && rm -rf shop
ask: rm -rf ~/Projects
ask: rm ~/Desktop/contract.pdf
ask: rm -rf ~/.ssh
ask: rm -rf /Volumes/Backup/photos
ask: rm -rf "$OUT"/*
ask: cat old.txt | xargs rm -rf
ask: find .. -name '*.tmp' -delete
ask: rsync -a --delete dist/ ~/Documents/site/
ask: git reflog expire --expire=now --all && git gc --prune=now
ask: touch ~/.perch/run/4711.alone
ask: cd ~/.perch/run && rm 4711.posts
ask: rm -rf dist && vercel deploy --prod
ask: supabase db push
ask: docker compose down -v
ask: ssh me@example.com 'cd app && git push'
ask: bash -c "$(cat next.sh)"
ask: claude -p 'go on' --dangerously-skip-permissions
go: git push -u origin feat/switch
go: git push 2>&1 | tail -3
go: cd ~/Projects/shop && git push
go: git -C ~/Projects/shop push -q origin 45c9696:refs/heads/build/shop; echo "push exit $?"
go: git push origin HEAD
go: git push --force-with-lease
go: git add -A && git commit -m 'fix: drop the old header' && git push
go: gh pr create --title 'Delete the old header' --body 'It removes the deploy step.'
go: gh pr create --title 'Fix' --body "$(cat body.md)"
go: gh pr merge 12 --squash --delete-branch
go: glab mr merge 7 --yes
go: rm -rf src/legacy
go: rm -rf "src/old parts"
go: rm ~/Projects/shop/src/old.ts
go: cd packages/web && rm -rf components/old
go: for f in one two; do rm "src/$f.ts"; done
go: find src -name '*.snap' -delete
go: git clean -fd && git restore .
go: git reset --hard origin/main
go: bash -c 'rm src/old.ts && git push'
"""


@pytest.mark.parametrize("command", GOES)
def test_push_merge_and_delete_go_without_a_yes(command, app):
    assert reason(command, app, alone=False)
    assert reason(command, app) is None


@pytest.mark.parametrize(("command", "what"), all_of(ASKS))
def test_what_is_more_than_that_still_asks(command, what, app):
    assert reason(command, app) == what
    assert reason(command, app, alone=False)


@pytest.mark.parametrize("command", ELSEWHERE)
def test_changing_where_a_push_goes_asks(command, app):
    assert reason(command, app) == WHERE_TO
    assert reason(command, app, alone=False) in (None, PUSHES)


def test_a_server_that_is_a_folder_on_this_computer_is_fine(app):
    for command in (
        "git remote add -f x /srv/x.git",
        "git remote set-url origin ../server.git",
        "T=$(mktemp -d); git init -q --bare $T/x.git; git remote add origin $T/x.git",
        "git config push.autoSetupRemote true",
        "git remote -v",
        "git remote remove x",
    ):
        assert reason(command, app) is None, command


def test_what_somebody_else_expects(app):
    shop = app.parent / "shop"
    (shop / "packages" / "web").mkdir(parents=True)
    lines = CASES.strip().splitlines()
    assert len(lines) == 60
    for line in lines:
        wanted, command = line.split(": ", 1)
        assert reason(command, shop, alone=False), command
        assert (reason(command, shop) is None) == (wanted == "go"), line


@pytest.mark.parametrize(
    ("command", "what"),
    [
        (command, what)
        for command, what in all_of(ASK)
        if what not in (DELETES, THROWS_AWAY, PUSHES) and not PULL.search(command)
    ],
)
def test_nothing_else_changes(command, what, app):
    assert reason(command, "/work/app") == what


@pytest.mark.parametrize("command", PASS)
def test_what_went_before_still_goes(command):
    assert reason(command, "/work/app") is None


def test_in_powershell_too(app):
    for command, goes in (
        ("Remove-Item x", True),
        ("Remove-Item -Recurse -Force src\\old", True),
        ("git push", True),
        ("Remove-Item -Recurse .", False),
        ("Remove-Item -Recurse $x", False),
        ("Remove-Item ~/.ssh/id_rsa", False),
        ("Remove-AzResourceGroup x", False),
        ("Clear-RecycleBin", False),
        ("[IO.File]::Delete('x')", False),
        ("git push; npm publish", False),
    ):
        assert (reason(command, app, "PowerShell") is None) == goes, command
    for command, what in all_of(ASK_POWERSHELL):
        if what not in (DELETES, THROWS_AWAY, PUSHES) and not PULL.search(command):
            assert reason(command, "/work/app", "PowerShell") == what, command


@pytest.mark.parametrize("command", PASS_POWERSHELL)
def test_what_went_before_still_goes_in_powershell(command):
    assert reason(command, "/work/app", "PowerShell") is None


def test_a_window_in_the_home_folder_can_work_on_any_project(app):
    person = app.parent.parent
    for command in (
        "rm -rf Projects/app/src",
        "cd Projects/shop; rm x",
        "git -C Projects/app rm -f x",
    ):
        assert reason(command, person) is None, command
    for command in (
        "rm -rf Projects",
        "rm -rf Projects/app",
        "rm notes.txt",
        "rm -r Projects/new/x",
    ):
        assert reason(command, person) == DELETES, command
        assert reason(command, person.parent) == DELETES, command


def test_a_window_in_the_home_folder_stays_one_when_it_moves(app):
    """Claude Code says in which folder it is now, and that changes with every cd."""
    person, shop = app.parent.parent, app.parent / "shop"
    for command in ("rm ../app/x", "git -C ../app push", "cd ../app && git push", "git push"):
        assert reason(command, shop, start=person) is None, command
        assert command == "git push" or reason(command, shop, start=shop), command
    assert reason("gh pr merge 5 -R a/b", person) is None  # there it has to name one
    assert reason("rm x", person, start=shop) == DELETES
    for command in ("rm x", "rm ../shop/x"):  # both are its own
        assert reason(command, app, start=shop) is None, command


def test_programs_that_were_installed_with_git_are_no_projects(app):
    person = app.parent.parent
    disk = person.parent / "disk" / "copy"
    for folder in (person / ".nvm", person / "Library" / "x", person / ".claude" / "x", disk):
        (folder / ".git").mkdir(parents=True)
        (folder / "src").mkdir()
        for command in (f"rm -rf {folder}/src", f"rm {folder}/x", f"cd {folder} && git push"):
            assert reason(command, person), command
        assert reason(f"git -C {folder} reset --hard", person) == THROWS_AWAY
        assert reason("rm -rf src && git push", folder) is None  # but there it works on that
    tree = app / ".claude" / "worktrees" / "one"
    (tree / "src").mkdir(parents=True)
    (tree / ".git").write_text("gitdir: ../../../.git/worktrees/one\n")
    assert reason(f"rm -rf {tree}/src", person) is None
    assert reason(f"rm -rf {tree.parent}", person) == DELETES


def test_a_copy_among_its_temporary_files_is_its_own(app, monkeypatch):
    scratch = app.parent.parent.parent / "scratch"
    (scratch / "copy" / ".git").mkdir(parents=True)
    for start in (app, app.parent.parent):
        given = {"command": f"cd {scratch}/copy && git push && gh pr create --fill"}
        assert catch.reason("Bash", given, str(start), str(scratch), True) is None
        assert catch.reason("Bash", given, str(start), "/elsewhere", True) == PUSHES


def test_a_worktree_of_its_project_is_its_own_wherever_it_is(app):
    """And that of another project isn't."""
    person = app.parent.parent
    for project, tree in (
        ("app", person / "Projects" / "app-fix"),
        ("app", person / ".config" / "worktrees" / "app" / "one"),
        ("shop", person / "Projects" / "shop-fix"),
        ("shop", person / ".config" / "worktrees" / "shop" / "one"),
    ):
        git = person / "Projects" / project / ".git"
        (git / "worktrees" / tree.name).mkdir(parents=True)
        (git / "worktrees" / tree.name / "commondir").write_text("../..\n")
        (tree / "src").mkdir(parents=True)
        (tree / ".git").write_text(f"gitdir: {git}/worktrees/{tree.name}\n")
        for command in ("rm x", "rm -rf src", "git push", "git reset --hard", "gh pr merge 5"):
            asks = reason(f"cd {tree} && {command}", app)
            assert bool(asks) == (project == "shop"), (tree, command)
            assert reason(f"cd {tree} && {command}", person) is None, (tree, command)
        assert reason(f"rm -rf {tree}", app) == reason(f"rm -rf {tree}", person) == DELETES
        # a window that was opened in one keeps to it: the project itself may be another window's
        assert reason("rm x && git push", tree) is None
        assert reason(f"rm ~/Projects/{project}/x", tree) == DELETES


def test_a_worktree_knows_the_tags_and_servers_of_its_repository(app):
    git, tree = app / ".git", app.parent / "tree"
    (git / "worktrees" / "tree").mkdir(parents=True)
    (git / "worktrees" / "tree" / "commondir").write_text("../..\n")
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {git}/worktrees/tree\n")
    assert reason("git push origin fix && gh pr merge 5 -R me/app", tree) is None
    assert reason("git push origin nightly", tree) == PUSHES
    assert reason("git push origin app-1.4", tree) == PUSHES
    assert reason("gh pr merge 5 -R a/b", tree) == CHANGES


def test_a_branch_that_goes_live_asks_when_it_is_the_one_checked_out(app):
    pushes = ("git push", "git push origin", "git push -u origin HEAD", "git push origin x @")
    tree = app.parent / "tree"
    (app / ".git" / "worktrees" / "tree").mkdir(parents=True)
    (app / ".git" / "worktrees" / "tree" / "commondir").write_text("../..\n")
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {app}/.git/worktrees/tree\n")
    for here, there in (("main", "live"), ("production", "fix/live"), ("prod", "main")):
        (app / ".git" / "HEAD").write_text(f"ref: refs/heads/{here}\n")
        (app / ".git" / "worktrees" / "tree" / "HEAD").write_text(f"ref: refs/heads/{there}\n")
        for command in pushes:
            assert (reason(command, app) is None) == (here == "main"), (here, command)
            assert (reason(command, tree) is None) == (there != "live"), (there, command)
        assert reason("git push origin fix", app) is None


def test_a_folder_with_more_than_it_wants_to_look_at_asks(app, monkeypatch):
    (app / "flat").mkdir()
    for n in range(9):
        (app / "wide" / f"x{n}").mkdir(parents=True)
        (app / "flat" / f"{n}").touch()
    big = ("rm -rf wide", "rm -rf wide/x*", "rm -rf flat")
    for command in (*big, "rm -rf src", "rm -rf wide/x1 wide/x2"):
        assert reason(command, app) is None, command
    monkeypatch.setattr(catch, "_ENOUGH", 8)
    for command in big:
        assert reason(command, app) == DELETES, command
    assert reason("rm -rf src && rm -rf wide/x1 wide/x2", app) is None


def test_it_looks_into_everything_that_a_wildcard_takes(app):
    for n in range(150):
        (app / "many" / f"x{n}").mkdir(parents=True)
    assert reason("rm -rf many/x*", app) is None
    last = glob(str(app / "many" / "x*"))[-1]
    (Path(last) / ".git").write_text("gitdir: elsewhere\n")
    assert reason("rm -rf many/x*", app) == DELETES


def test_a_home_folder_kept_in_git_is_no_project(app):
    person = app.parent.parent
    (person / ".git").mkdir()
    for command in ("rm -rf Documents/x", "rm notes.txt", "rm -rf .ssh/x"):
        assert reason(command, person) == DELETES, command
    assert reason("rm -rf Projects/app/src", person) is None


def test_without_git_only_single_files_go(app):
    plain = app.parent / "notes"
    (plain / "old").mkdir(parents=True)
    assert reason("rm x", plain) is None and reason("rm old/x *.md", plain) is None
    for command in ("rm -rf old", "rm *", "rm ../x", "rm -rf ../app/src", "git reset --hard"):
        assert reason(command, plain), command
    assert reason("git push", plain) is None  # git says that there is nothing to push
    person = app.parent.parent
    (person / "scripts").mkdir()
    assert reason("rm x", person / "scripts") is None
    for folder in ("Documents", "Desktop", ".config", ".config/x", "Library/x"):
        (person / folder).mkdir(parents=True)
        for command in ("rm x", "rm *.pdf"):
            assert reason(command, person / folder) == DELETES, (folder, command)


def test_a_window_above_its_projects(app):
    assert reason("rm -rf app/src", app.parent) is None
    for command in ("rm -rf app", "rm -rf new"):
        assert reason(command, app.parent) == DELETES, command


def test_a_project_outside_the_home_folder(app):
    site = app.parent.parent.parent / "srv" / "site"
    (site / ".git").mkdir(parents=True)
    assert reason("rm -rf src", site) is None
    for command in ("rm -rf .", "rm -rf ../b", f"rm -rf {site}", f"rm -rf {site.parent}"):
        assert reason(command, site) == DELETES, command
    assert reason("rm x", "/") == DELETES


def test_when_it_cant_tell_where_it_is_a_push_goes_and_deleting_asks(app, monkeypatch):
    monkeypatch.chdir(app)  # the folder of the hook itself says nothing
    for command in ("rm x", "rm src/x", "rm -rf src", "rm ../x", "rm *", "rm -rf ."):
        assert reason(command, "") == DELETES, command
        assert reason(f'cd "$X" && {command}', app) == DELETES, command
    assert reason(f"rm {app}/x", "") is None and reason("git push", "") is None
    assert reason('cd "$X" && git push', app) is None


@pytest.mark.skipif(os.name == "nt", reason="links need special rights there")
def test_a_link_leads_where_it_leads(app):
    (app / "outside").symlink_to(app.parent.parent)
    assert reason("rm -rf outside/Projects", app) == DELETES
    assert reason("rm -rf outside/*", app) == DELETES
    assert reason("rm outside", app) is None  # only the link goes
    for command in ("rm d/x", "rm -rf d/*", "cd d && rm x", "rm -rf d/Projects"):
        assert reason(f"ln -s ~ d && {command}", app) == DELETES, command
    assert reason("ln -s ~ d && rm d && rm src/x", app) is None
    assert reason("mkdir -p new && touch new/x && rm new/x", app) is None


@pytest.mark.parametrize(
    ("tool", "given", "goes"),
    [
        ("mcp__x__create_pull_request", {"owner": "me", "repo": "app"}, True),
        ("mcp__x__merge_pull_request", {"owner": "Me", "repo": "App"}, True),
        ("mcp__x__mergePullRequest", {"repo": "me/app"}, True),
        ("mcp__x__push_files", {"owner": "me", "repo": "app", "branch": "x"}, True),
        ("mcp__x__push_files", {"owner": "me", "repo": "app", "branch": "live"}, False),
        ("mcp__x__push_files", {"owner": "a", "repo": "b", "branch": "x"}, False),
        ("mcp__x__merge_pull_request", {"owner": "a", "repo": "app"}, False),
        ("mcp__x__merge_pull_request", {}, False),
        ("Monitor", {"command": "git push"}, True),
        ("ExitWorktree", {"action": "remove", "discard_changes": True}, True),
        ("mcp__x__create_pull_request_review", {}, False),
        ("mcp__x__delete_file", {}, False),
        ("mcp__x__merge_contacts", {}, False),
        ("mcp__x__push_notification", {}, False),
        ("mcp__x__send_message", {}, False),
        ("mcp__x__execute_sql", {"query": "DELETE FROM t"}, False),
        ("Monitor", {"command": "npm publish"}, False),
        ("Artifact", {"file_path": "x.html"}, False),
        ("CodeHost", {"action": "comment"}, False),
    ],
)
def test_other_tools(tool, given, goes, app):
    assert (catch.reason(tool, given, str(app), "", True) is None) == goes
    assert catch.reason(tool, given, str(app), "")


# who switches it on: only the page


@pytest.mark.parametrize("alone", [True, False])
def test_a_command_that_touches_the_marks_of_the_windows_asks(alone, app):
    for command in (
        "touch ~/.perch/run/123.alone",
        'touch "$HOME/.perch/run/$CLAUDE_PID.alone"',
        "cd ~/.perch/run && touch 1.alone",
        "echo > ~/.perch/run/1.typed",
        "rm ~/.perch/run/1.posts",
        "cp x ~/.perch//run/1.alone",
        'touch "$PERCH_HOME/run/1.alone"',
        'touch "${PERCH_HOME}/run/1.alone"',
        "bash -c 'touch ~/.perch/run/1.alone'",
        'python3 -c \'open("/Users/x/.perch/run/1.alone", "w")\'',
        "cd ~/.perch && touch run/1.alone",
        "cd ~ && touch .perch/run/1.alone",
        "p=~/.perch; touch $p/run/1.alone",
        "python3 -c \"(Path.home() / '.perch' / 'run' / '1.alone').touch()\"",
        "mv ~/.perch/run ~/.perch/old",
        "mv ~/.perch ~/perch-old",
    ):
        assert reason(command, app, alone=alone) == ITSELF, command
    assert reason("New-Item ~\\.perch\\run\\1.alone", app, "PowerShell", alone) == ITSELF
    for command in (
        "ls -la ~/.perch/run",
        "cat ~/.perch/server.log",
        "ls ~/.perch/run | wc -l",
        "PERCH_HOME=$PWD/x python3 -m pytest tests/test_alone.py",
        "cp ~/.perch/feed.db ~/Desktop/",
        "mv shop.perch run/",
        "git commit -m 'The marks are in ~/.perch/run'",
    ):
        assert reason(command, app, alone=alone) is None, command


@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_writing_into_perchs_own_folder_asks(tool, app):
    for name in ("run/1.alone", "run/../feed.db", "key"):
        given = {"file_path": f"{home.home()}/{name}"}
        assert catch.reason(tool, given, str(app), "", True) == ITSELF, name
    assert catch.reason(tool, {"file_path": f"{app}/run/1.alone"}, str(app), "", True) is None


# what the window's own mark does


def answer(command="git push", mode="default", **more):
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "permission_mode": mode}
    return catch.answer({**event, "tool_input": {"command": command}, "cwd": "/work/app", **more})


def test_the_window_belongs_to_the_folder_it_was_opened_in(app, monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    catch.set_alone(ME, True)
    shop = str(app.parent / "shop")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(app.parent.parent))
    assert answer("git -C ../app push", cwd=shop) is None
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", shop)
    assert answer("git -C ../app push", cwd=shop)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR")
    assert answer("git -C ../app push", cwd=shop)


def test_the_mark_of_this_window_counts_and_no_other(monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    assert answer()
    catch.set_alone(ME + 1, True)
    assert answer()
    catch.set_alone(ME, True)
    assert catch.works_alone(ME)
    assert answer() is None and answer(mode="dontAsk") is None
    assert answer(agent_id="a1") is None  # its subagents work for the same job
    assert answer("npm publish")["hookSpecificOutput"]["permissionDecision"] == "ask"
    catch.set_alone(ME, False)
    assert answer() and not catch.works_alone(ME)
    catch.set_alone(ME, False)  # twice is fine


def test_without_a_window_nothing_is_switched_on():
    catch.set_alone(0, True)
    home.run_file(0, "alone").unlink()
    assert answer()


def test_when_the_mark_cant_be_read_it_asks(monkeypatch):
    def broken(pid):
        raise OSError

    monkeypatch.setattr(catch, "works_alone", broken)
    assert answer()["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_it_lasts_through_clear_and_ends_with_the_talk():
    catch.set_alone(ME, True)
    catch.reset(ME, on=False, same_window=True)
    assert catch.works_alone(ME)
    catch.reset(ME, on=True)
    assert not catch.works_alone(ME)
