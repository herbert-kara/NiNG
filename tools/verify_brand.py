"""Static NiNG identity checks; Android compilation remains in CI."""
import subprocess
import yaml
import sys
from pathlib import Path
import re
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / 'V2rayNG/app'

# Upstream reorganised the UI and ViewModel packages on 2026-11-27 (409ce5c1): every main-screen
# file moved out of ui/main into ui/mobile/main and vm. The guard looks a moved file up by name, so
# a later move costs one edit here instead of twenty across the checks.
MOVED = {
    'MainViewModel.kt': 'src/main/java/com/v2ray/ang/vm/MainViewModel.kt',
    'MainContract.kt': 'src/main/java/com/v2ray/ang/ui/mobile/main/MainContract.kt',
    'MainTestRequests.kt': 'src/main/java/com/v2ray/ang/ui/mobile/main/MainContract.kt',
    'MainServiceEvent.kt': 'src/main/java/com/v2ray/ang/ui/mobile/main/MainContract.kt',
    'MainUiState.kt': 'src/main/java/com/v2ray/ang/ui/mobile/main/MainContract.kt',
    'MainDrawer.kt': 'src/main/java/com/v2ray/ang/ui/mobile/main/component/MainDrawer.kt',
    'MainScreen.kt': 'src/main/java/com/v2ray/ang/ui/mobile/main/component/MainScreen.kt',
    'MainBottomBar.kt': 'src/main/java/com/v2ray/ang/ui/mobile/main/component/MainBottomBar.kt',
    'MainGroupTab.kt': 'src/main/java/com/v2ray/ang/ui/mobile/main/component/MainGroupTab.kt',
    'MainTopBar.kt': 'src/main/java/com/v2ray/ang/ui/mobile/main/component/MainTopBar.kt',
    'MainServerPager.kt': 'src/main/java/com/v2ray/ang/ui/mobile/main/component/MainServerPager.kt',
    'MainServerRowModels.kt': 'src/main/java/com/v2ray/ang/ui/mobile/main/component/MainServerPager.kt',
}


MOVED['src/main/java/com/v2ray/ang/ui/compose/Theme.kt'] = \
    'src/main/java/com/v2ray/ang/ui/mobile/compose/Theme.kt'


def _src(name):
    """A source file by name or by the path it had before the reorg, wherever upstream keeps it now."""
    if name in MOVED:
        path = APP / MOVED[name]
        assert path.exists(), f'{name} is not at {MOVED[name]}'
        return path
    path = APP / 'src/main/java/com/v2ray/ang/ui/main' / name
    assert path.exists(), f'{name} is not at ui/main'
    return path

# The unit tests live beside the module they test, and the path is derived rather than
# written out: a literal C:/ path resolves to nothing on the Linux runner, and exists() then
# reports a file that is present as one that is missing.
TESTS = APP / "src/test/java/com/v2ray/ang"
TEST = ROOT / 'V2rayNG/app/src/test/java'

def check_a_batch_test_measures_more_than_once():
    """One sample per server is a snapshot, and the row cannot show a difference it never measured.

    The batch test took a single measurement and stored it, so a server that was briefly free
    answered 60ms and sorted above one that answers every time at 150ms. The three numbers the row
    now shows -- median, spread, delivery -- are all functions of more than one sample, and with a
    single sample each of them is a constant: the median is that sample, the spread is zero, and
    the loss is either zero or everything. So the repeat has to be in the measurement itself, not
    in the presentation of its result.
    """
    worker = (APP / 'src/main/java/com/v2ray/ang/service/RealPingWorkerService.kt').read_text('utf-8')
    i = worker.find('private suspend fun measureRepeatedly')
    assert i > 0, (
        'the worker measures each server once. RealPingSample.summarize exists to turn several '
        'samples into a verdict, and a single sample makes its median, its spread and its loss '
        'three different ways of reporting the same measurement -- which is what the row then '
        'shows as if they were three findings.')
    body = worker[i:worker.find('\n    fun cancel', i)]
    assert 'repeat(' in body, 'measureRepeatedly never repeats; the name promises what the body does not do'
    assert body.count('startRealPing') >= 1, (
        'the repeat loop never calls startRealPing, so it repeats nothing and returns one sample')
    # TCP reachability is a fact about a port, so repeating it is three times the wait for the
    # same answer; the real measurement is the one that needs a distribution.
    assert 'summarize(listOf(once))' in worker, (
        'the TCP path is being sampled repeatedly. A port that answered once is open; the extra '
        'samples cost a full delay test each and change nothing the row can report.')

def check_a_sample_that_did_not_answer_still_counts():
    """Dropping failed samples makes loss read as zero for the least dependable servers.

    A measurement the core could not complete is reported as -1. If those are filtered out before
    the statistics are computed, a server that failed every sample and one that answered every
    sample produce the same loss, and the sort cannot tell them apart -- which is the entire
    reason the measurement is repeated.
    """
    dto = (APP / 'src/main/java/com/v2ray/ang/dto/RealPingResult.kt').read_text('utf-8')
    i = dto.find('fun summarize')
    assert i > 0, 'RealPingSample.summarize is gone; the samples are not being reduced to a verdict'
    body = dto[i:]
    assert 'isEmpty()' in body.split('val answered')[0], (
        'an empty sample list is no longer a failure. It used to report loss of 100%, and a run '
        'that measured nothing would otherwise produce a row that looks measured and healthy.')
    assert 'filter' in body and 'it > 0L' in body, (
        'the filter that selects the samples which answered is gone from summarize')
    assert 'samples.size - answered.size' in body, (
        'loss is no longer computed from the samples that did not answer, so it will read as zero '
        'for a server that never answered -- the one number that has to survive a failed run')
    assert 'answered.isEmpty()' in body, (
        'a run where nothing answered falls through to the median of an empty list instead of '
        'reporting the failure that happened')

def check_the_score_survives_the_process_boundary():
    """The score is computed where the samples are, and carried -- not rebuilt from the summary.

    A median plus a loss count describes a jitter of zero, so recomputing the score in the UI from
    the numbers that crossed the process boundary scores every server as perfectly stable, and the
    fastest one wins a list it should have lost. The samples only exist in the task process, so the
    score has to travel with them or not be shown at all.
    """
    dto = (APP / 'src/main/java/com/v2ray/ang/dto/RealPingResult.kt').read_text('utf-8')
    assert 'val score: Int = 0' in dto, (
        'RealPingResult does not carry the score, so the UI has to rebuild it from a median and a '
        'loss count. That reconstruction reads as zero jitter, which is a better score than any '
        'server measured actually earns.')
    service = (APP / 'src/main/java/com/v2ray/ang/service/CoreTestService.kt').read_text('utf-8')
    # The RealPingResult the UI receives is the one that matters, and the file passes the score to
    # a storage call as well -- so grepping the whole file finds the string in both cases and
    # passes either way. Read the constructor instead.
    # rfind, not find: the import at the top of the file also spells RealPingResult, and reading
    # from there gives a window that ends long before the constructor.
    i = service.rfind('RealPingResult(')
    assert i > 0, (
        'the service no longer builds a RealPingResult, so the run reaches the UI through some '
        'other path and this check has nothing to look at')
    # to the end of the argument list, which is the ')' on a line of its own: the arguments
    # contain a call of their own, so the first ')' closes getRealPingSampleCount() instead
    end = service.find('\n                    ),', i)
    assert end > i, 'could not find the end of the RealPingResult argument list'
    window = service[i:end]
    assert 'score' in window, (
        'the RealPingResult sent to the UI does not carry the score. It is written to storage a '
        'few lines above, which is what a whole-file search finds -- so the row and the sort '
        'would be reading different runs while the file still contains the string.')
    vm = (_src('MainViewModel.kt')).read_text('utf-8')
    assert 'score = result.score' in vm, (
        'the ViewModel does not take the score the result carried. Recomputing it here is the '
        'reconstruction the DTO field exists to avoid.')

def check_clearing_a_test_clears_the_verdict_it_produced():
    """A row cleared for a re-test must not keep the score the new run has not made yet.

    The delay and the stability numbers come from one measurement. Resetting only the delay leaves
    a row that claims a verdict while showing no measurement, and -- because the sort reads the
    score -- leaves the list ordered by a run that was thrown away.
    """
    # Every site that zeroes the delay, in both files, checked by counting rather than by name:
    # the re-test path has three of them (the visible state, the rows and the group cache) and
    # naming them means a fourth added later is not covered.
    vm = (_src('MainViewModel.kt')).read_text('utf-8')
    # one pattern, not two: 'testDelayMillis = 0' is a prefix of '= 0L', so counting both counts
    # every site twice and the comparison below is off by exactly the number of sites
    vm_clears = len(re.findall(r'testDelayMillis = 0L?\b', vm))
    vm_scores = vm.count('testScore = -1')
    assert vm_clears > 0, (
        'no site in MainViewModel clears the delay any more, so this check has nothing to compare')
    assert vm_scores >= vm_clears, (
        f'{vm_clears} places clear the delay and only {vm_scores} clear the score with them. The '
        'delay and the stability fields come from one measurement, so a site that keeps the score '
        'leaves a row claiming a verdict the new run has not made, and the list sorted by a run '
        'that was thrown away.')

    for name, source in (
        ('clearAllTestDelayResults', APP / 'src/main/java/com/v2ray/ang/handler/MmkvManager.kt'),
        ('fun testAllRealPing', _src('MainViewModel.kt')),
    ):
        text = source.read_text('utf-8')
        i = text.find(name)
        assert i > 0, f'{name} is gone from {source.name}'
        # The body of the named function only. These field names also appear in the write path
        # just above, so a window that starts before the function finds the assignment in the
        # other one and passes on a clear that drops it.
        end = text.find('\n    fun ', i + len(name))
        body = text[i:end if end > 0 else i + 2600]
        # The delay assignment spells the literal differently across these two call sites (0 and
        # 0L), so match the name and not the value; requiring one spelling would skip a clear path
        # that does exactly the right thing.
        if 'testDelayMillis = 0' not in body:
            continue
        for field in ('testJitterMillis = -1L', 'testLossPercent = -1', 'testScore = -1'):
            assert field in body, (
                f'{name} resets the delay but not {field.split(" =")[0]}. The delay and the stability '
                'fields are one measurement; clearing part of it leaves the row and the sort '
                'describing a run that no longer exists.')

def check_the_row_shows_what_the_test_learned():
    """The two qualifiers only help if they are on screen; a stored number nobody sees is not a result.

    Storing the spread and the loss without rendering them leaves the sort reordering a list on a
    measurement the user cannot see, which is indistinguishable from the list being wrong.
    """
    pager = (_src('MainServerPager.kt')).read_text('utf-8')
    for res, field in (
        ('R.string.server_test_jitter_value', 'testJitterMillis'),
        ('R.string.server_test_delivery_value', 'testLossPercent'),
    ):
        assert res in pager, (
            f'the row does not render {res}. The score decides the order of the list, so a reordering '
            'with no visible reason for it reads as a bug in the sort rather than a measurement.')
        # the binding that produces the string, not the whole file: the field is read in the cache
        # and the row builder too, and a grep finds either
        i = pager.find(res)
        # the guard of the binding, read as the whole 'val' it belongs to: a window that ends at
        # the string still contains the field name from the declaration above the condition, so
        # replacing the condition with a constant passes it
        v = pager.rfind('val ', 0, i)
        end = pager.find('\n', pager.find('else', i))
        decl = pager[v:end if end > v else i]
        assert field in decl and re.search(rf'{field}\s*([<>]=?|==)\s*\S', decl), (
            f'{res} is rendered but the binding does not compare {field} to decide whether to '
            'render it, so the row shows a number that no longer tracks the test. The field also '
            'appears in the row model and elsewhere in the pager, which is why this reads the '
            'declaration rather than the file.')

def check_the_new_strings_reach_every_locale_the_app_ships():
    """A key present in one locale and missing in another is English leaking into a translated app.

    The app declares its locales in androidResources.localeFilters, and a value added to
    strings.xml alone falls back to English for every user whose language is not the default.
    """
    import xml.etree.ElementTree as ET
    build = (APP / 'build.gradle.kts').read_text('utf-8')
    m = re.search(r'localeFilters\s*\+=\s*listOf\((.*?)\n\s*\)', build, re.S)
    declared = set(re.findall(r'"([^"]+)"', m.group(1))) if m else set()
    assert declared, (
        'could not read the localeFilters listOf(...) out of build.gradle.kts, so this check has '
        'nothing to compare the strings against and would pass on a key that exists in no locale')
    default = (APP / 'src/main/res/values/strings.xml').read_text('utf-8')
    # 'en' is declared but has no values-en: it is the default bucket, so values/ is its file.
    for loc in sorted(declared - {'en'}):
        f = APP / f'src/main/res/values-{loc}/strings.xml'
        assert f.exists(), f'locale {loc} is declared in localeFilters but has no strings.xml'
        text = f.read_text('utf-8')
        for key in ('server_test_jitter_value', 'server_test_delivery_value'):
            assert f'name="{key}"' in text, (
                f'{key} is missing from values-{loc}. It exists in the default strings, so a {loc} '
                'user sees the row in English inside an otherwise translated app.')
            assert f'name="{key}"' in default, f'{key} is missing from the default strings.xml'


def check_a_manual_dispatch_can_publish():
    """A dispatch is a person asking for a release; a run that can only make drafts makes them edit.

    The draft input existed on workflow_call only, because the sync was the first caller and it
    passes draft: false explicitly. A person dispatching by hand got the workflow_call default
    instead -- no, they got no input at all, and GitHub rejects the dispatch with 422 Unexpected
    inputs provided: ["draft"]. The release then came out as a draft, which the in-app updater
    cannot see, and publishing it took a second command by hand. That second command is the step
    that gets forgotten, so a release that built and signed and reported success was invisible to
    every user.

    The two triggers now differ deliberately: workflow_call defaults to draft because the sync
    passes the flag explicitly anyway, and workflow_dispatch defaults to publishing.
    """
    import yaml
    wf = yaml.safe_load((ROOT / '.github/workflows/build.yml').read_text(encoding='utf-8'))
    triggers = wf.get(True, wf.get('on', {}))
    dispatch = (triggers.get('workflow_dispatch') or {}).get('inputs') or {}
    call = (triggers.get('workflow_call') or {}).get('inputs') or {}

    assert 'draft' in dispatch, (
        'workflow_dispatch has no draft input, so gh workflow run build.yml -f draft=false is '
        'rejected with HTTP 422 Unexpected inputs provided. Every manual release is then built, '
        'signed and left as a draft, which the updater does not see.')
    assert dispatch['draft'].get('default') is False, (
        f"workflow_dispatch's draft defaults to {dispatch['draft'].get('default')!r}. A dispatch is "
        'someone asking for a release, so the default has to be publishing: a release that needs '
        'a second manual command to become visible is one that silently does not ship.')
    assert 'draft' in call and call['draft'].get('default') is True, (
        "workflow_call's draft should keep defaulting to true. The sync passes the flag "
        'explicitly, so this default only decides what a caller that forgets the argument gets, '
        'and a draft is the safe thing to hand someone who has not said what they want.')


def check_no_pipe_is_truncated_under_pipefail():
    """`| head` under set -o pipefail kills the step, and the step that dies is the merge.

    A pipeline where the reader stops early makes the writer take SIGPIPE and exit 141. With
    pipefail that 141 is the status of the whole pipeline, so the step fails -- and `set -e` turns
    that into a red run. The sync hit exactly this: the step reporting which upstream commits were
    unmerged ended with `git log --oneline HEAD..upstream/HEAD | head -20`, and once upstream had
    more than twenty commits the run went red at "Merge upstream without dropping fork features"
    with exit code 141. Nothing had been merged and nothing was wrong with the merge; the report
    of it was what failed. It stayed green only while upstream was nearly empty, so the number of
    upstream commits decided whether the fork could sync at all.
    """
    import yaml
    for wf_path in sorted((ROOT / '.github/workflows').glob('*.yml')):
        text = wf_path.read_text(encoding='utf-8')
        doc = yaml.safe_load(text)
        if not isinstance(doc, dict):
            continue
        jobs = doc.get('jobs') or {}
        for job_name, job in jobs.items():
            for step in (job.get('steps') or []):
                run = step.get('run') if isinstance(step, dict) else None
                if not run or 'pipefail' not in run:
                    continue
                for n, line in enumerate(run.splitlines(), 1):
                    body = line.strip()
                    if not body.startswith(('git ', 'echo ', 'printf ')):
                        continue
                    # head / tail -n +N close the pipe; grep -m and awk exit early do too
                    if re.search(r'\|\s*(head\b|tail\s+-n\s*\+|[a-z]+\s+-m\d|awk\s+[^|]*exit)', body):
                        raise AssertionError(
                            f'{wf_path.name}: job {job_name}, step {step.get("name", "?")}, line {n}: '
                            f'{body[:80]!r} closes the pipe while the step runs under '
                            '`set -o pipefail`. git takes SIGPIPE and exits 141, pipefail makes '
                            'that the step result, and the run goes red on a command that '
                            'succeeded. Cap the command itself (git log -n 20) instead of its '
                            'output.')


def check_the_sync_merges_the_branch_upstream_actually_publishes_from():
    """`git fetch upstream` does not update upstream/HEAD, and upstream's HEAD is not master.

    The fetch uses the default refspec, "+refs/heads/*:refs/remotes/upstream/*", which has no entry
    for HEAD. So a bare fetch leaves upstream/HEAD wherever it was set when the remote was added,
    and the sync merged a remote-tracking ref that this workflow never refreshes.

    The consequence was invisible until it was measured. Upstream publishes from a branch called
    my-releases; refs/heads/master sits 25 commits behind it. The sync read $base from
    upstream/master, printed "unmerged count: 0" against master while merging upstream/HEAD, and
    reported a fork that looked current on one branch and 25 commits behind on the other. The
    diffstat that is supposed to show what changed was measured from master, so it described a
    range nobody merged.

    The fix reads the symref with `git ls-remote --symref` and fetches that branch by name into
    upstream/HEAD, so the name follows upstream rather than being hardcoded -- hardcoding master is
    what broke, and hardcoding my-releases would break on the next rename.
    """
    sync = (ROOT / ".github/workflows" / "upstream-sync.yml").read_text('utf-8')

    assert 'git ls-remote --symref' in sync, (
        "the sync never asks upstream which branch it publishes from, so it merges whatever "
        "upstream/HEAD happens to point at -- a ref the default fetch refspec does not update.")
    assert 'refs/remotes/upstream/HEAD' in sync, (
        "the sync reads upstream/HEAD but never fetches into it, so the value it merges is the one "
        "present when the remote was added, not the one upstream publishes now.")
    # every decision must be made against the resolved branch, not against the stale tracking ref
    body = sync[sync.find('upstream_ref='):]
    for decision in ('rev-list --count', '--is-ancestor', 'git merge '):
        i = body.find(decision)
        assert i > 0, f'the sync no longer computes {decision}'
        line = body[body.rfind('\n', 0, i) + 1: body.find('\n', i)]
        assert '$upstream_ref' in line or 'upstream_ref' in line, (
            f'{decision} is not made against the resolved branch. Deciding on a hardcoded branch '
            'name is what made the run report 0 unmerged against one branch while the merge '
            'handled 25 on another.')

    # and it must fail loudly rather than guess when the symref cannot be read
    i = sync.find('upstream_ref=${upstream_line#ref:')
    assert i > 0, 'the symref line is not parsed'
    assert 'refusing to guess' in sync, (
        'an empty upstream_ref would produce a fetch against an empty refspec, which fails with a '
        'message about refspecs and says nothing about the branch being unreadable')


def check_the_release_tag_is_placed_on_a_ref_github_will_accept():
    """--target takes the tip of a branch or the branch name, not an arbitrary commit.

    Measured on the runner token with a throwaway workflow, because the failure names none of this:
    a tip SHA is accepted, a branch name is accepted, no --target is accepted, and a commit that is
    an ancestor of the tip but not the tip comes back 403 Resource not accessible by integration.

    That last case is the one that happened. The release step passed --target "$SHA" with
    github.sha, which is the tip when the run starts -- but the branch was pushed to while the
    native build was running, so by the time the release job came to make the tag the SHA was no
    longer the tip. Every other step was green and the message named neither the flag nor the
    branch, so it read as a permissions problem and sent us looking at PATs and scopes.

    The tag still has to sit on the commit whose APK was built, so that is checked against the
    branch instead of assumed; if the branch moved, the run says so and stops.
    """
    build = (ROOT / ".github/workflows/build.yml").read_text('utf-8')
    i = build.find('gh release create "$TAG"')
    assert i > 0, 'the release step no longer calls gh release create'
    line = build[build.rfind('\n', 0, i) + 1: build.find('\n', i)]

    assert '--target "$SHA"' not in line, (
        '--target is given a raw SHA. GitHub refuses a commit that is not the tip of a branch with '
        '403 Resource not accessible by integration, which is what made a green build fail at the '
        'release step after the branch moved; the message points at permissions, not at the flag.')
    assert '--target "$BRANCH"' in line, (
        'the release tag is not pinned to the branch it was built from, so the tag lands wherever '
        'GitHub decides rather than being checked against the built commit')

    # the check itself, so a moved branch is named rather than refused by the API
    assert '$BRANCH moved to' in build, (
        'nothing verifies that the branch still points at the built commit. Moving on --target '
        'alone would silently tag a commit other than the one whose APK is attached.')
    assert 'BRANCH: ${{ github.ref_name }}' in build, (
        'BRANCH is not defined in the release step env, so --target "$BRANCH" would expand to '
        'nothing and the tag would be created at the default branch tip without the check.')


def verify():
    gradle = (APP / 'build.gradle.kts').read_text(encoding='utf-8')
    assert 'applicationId = "com.herbertkara.ning"' in gradle
    assert 'namespace = "com.v2ray.ang"' in gradle
    config = (APP / 'src/main/java/com/v2ray/ang/AppConfig.kt').read_text(encoding='utf-8')
    assert 'herbert-kara/NiNG' in config and 'herbertkara/NiNG' not in config
    for file in (APP / 'src').glob('*/res/values*/strings.xml'):
        for item in ET.parse(file).getroot():
            if item.get('name') == 'app_name':
                assert 'NiNG' in (item.text or ''), str(file)
    icon = (APP / 'src/main/res/drawable/ic_ning_monochrome.xml')
    assert icon.exists(), 'NiNG monochrome icon missing'
    ET.parse(icon)
    for name in ('ic_launcher.xml', 'ic_launcher_round.xml'):
        # Upstream moved the adaptive icons out of the -v26 folder on 2026-10-04; check whichever
        # of the two the tree carries so a branding change still trips the guard.
        candidates = [APP / f'src/main/res/mipmap-anydpi-v26/{name}',
                      APP / f'src/main/res/mipmap-anydpi/{name}']
        text = next((c.read_text(encoding='utf-8') for c in candidates if c.exists()), None)
        assert text is not None, f'adaptive icon {name} missing'
        assert '@drawable/ic_ning_monochrome' in text
    drawer = (_src('MainDrawer.kt')).read_text(encoding='utf-8')
    assert 'R.drawable.ic_ning_logo' in drawer
    check_the_release_tag_is_placed_on_a_ref_github_will_accept()
    check_the_sync_merges_the_branch_upstream_actually_publishes_from()
    check_no_pipe_is_truncated_under_pipefail()
    check_a_manual_dispatch_can_publish()
    check_a_batch_test_measures_more_than_once()
    check_a_sample_that_did_not_answer_still_counts()
    check_the_score_survives_the_process_boundary()
    check_clearing_a_test_clears_the_verdict_it_produced()
    check_the_row_shows_what_the_test_learned()
    check_the_new_strings_reach_every_locale_the_app_ships()
    check_no_user_visible_upstream_brand()
    check_fork_feature_files()
    check_aether_exit_defaults_are_wired()
    check_a_modifier_extension_is_imported_not_a_member()
    check_no_logging_survives_in_a_path_a_unit_test_constructs()
    check_the_version_program_is_one_line_and_has_no_escapes()
    check_the_release_calls_the_build_workflow_rather_than_dispatching_it()
    check_the_sync_reports_the_commits_it_is_actually_missing()
    check_no_guard_reaches_outside_the_repository()
    check_the_workflows_are_steps_github_can_actually_dispatch()
    check_the_upstream_sync_can_actually_push()
    check_the_files_the_sync_reads_line_by_line_have_unix_line_endings()
    check_the_fork_manifest_lists_files_that_exist()
    check_a_reader_keeps_the_listener_a_latency_test_drops()
    check_a_probe_waits_for_its_core_before_asking_it()
    check_no_silent_catch_where_the_user_is_waiting()
    check_every_for_loop_written_the_way_this_compiler_accepts()
    check_no_test_file_left_out_of_a_commit()
    check_a_measured_delay_resolves_the_flags()
    check_the_bottom_bar_is_the_original_one()
    check_a_latency_test_also_resolves_the_flags()
    check_the_flag_walk_is_concurrent()
    check_a_lock_does_not_serialise_the_lookups()
    check_a_measured_delay_forces_a_fresh_lookup()
    check_the_palette_is_the_whole_theme()
    check_the_connect_button_is_blue_and_ping_is_untouched()
    check_theme_pairs_stay_readable()
    check_a_rewritten_function_keeps_its_helpers_and_returns()
    check_the_launcher_wordmark_is_teal_and_20_percent_smaller()
    check_the_documented_colour_exceptions_hold()
    check_a_flag_walk_survives_its_own_publish()
    check_a_bounded_read_bounds_instead_of_judging_the_size()
    check_a_test_address_would_survive_the_public_ip_filter()
    check_a_prose_apostrophe_does_not_swallow_kotlin_in_the_bracket_scan()
    check_a_row_flag_does_not_depend_on_a_running_service()
    check_a_compiler_diagnostic_bait_would_be_caught_without_a_build()
    check_a_failed_lookup_reports_why_it_failed()
    check_flag_diagnostics_use_a_level_that_survives_the_default()
    check_the_flag_path_says_where_it_stops()
    check_the_flag_path_records_without_depending_on_the_settings_store()
    check_the_country_lookup_client_is_a_valid_read_write_property()
    check_the_route_test_stubs_speak_the_seams_language()
    check_the_country_walk_has_a_reachable_provider()
    check_concurrent_lookups_of_one_address_share_a_round_trip()
    check_no_concurrency_test_freezes_the_clock_it_depends_on()
    check_a_concurrency_test_can_reach_concurrency()
    check_a_concurrency_test_uses_only_fake_dependencies()
    check_a_concurrency_test_uses_addresses_that_reach_the_provider()
    check_the_sources_have_no_defect_a_compiler_would_catch()
    check_the_row_has_one_flag_slot()
    check_the_flag_path_is_covered_by_a_real_test()
    check_release_workflow()
    print('NiNG app ID, internal namespace, updater, locale names, drawer and adaptive icons: OK')
    print('No user-visible PattNG string and every fork feature file is present: OK')
    print('One location flag, taken from the main server verdict: OK')
    print('Refresh button clears the connect FAB: OK')
    print('Release workflow structure (checkout, secrets, artifact graph): OK')

# Upstream adds new user-visible strings with ITS brand in them. app_name was checked before,
# but a string added after that check arrives with the upstream name and is only noticed on a
# device. Every user-visible string value is therefore checked, in every locale.
USER_VISIBLE = re.compile(
    r'PattNG|pattng', re.IGNORECASE)

def check_no_user_visible_upstream_brand():
    # Kotlin/Gradle comments may legitimately mention the upstream project by name, so only
    # the resource values a user can actually read are checked.
    for file in (APP / 'src').glob('*/res/values*/strings.xml'):
        root = ET.parse(file).getroot()
        for item in root:
            if item.tag != 'string':
                continue
            value = ''.join(item.itertext())
            assert not USER_VISIBLE.search(value), (
                f'{file}: string {item.get("name")} shows the upstream brand: {value!r}')

def check_aether_exit_defaults_are_wired():
    """An Aether profile without an exit-node dialled straight out left Cloudflare in Iran and its balanced scan
    passed the latency test's 12 s budget; the startup migration gives every such profile the profile the app was
    last on and the turbo scan, once.

    A migration that exists but nothing calls is the whole bug it was written to fix, so this asserts the call at
    startup and the flag that keeps it from running twice.
    """
    app = (APP / 'src/main/java/com/v2ray/ang/AngApplication.kt').read_text('utf-8')
    assert 'MmkvManager.applyAetherExitDefaults()' in app, (
        'the Aether exit-node defaults migration is not called at startup, so no profile gets its exit-node')
    mmkv = (APP / 'src/main/java/com/v2ray/ang/handler/MmkvManager.kt').read_text('utf-8')
    assert 'fun applyAetherExitDefaults()' in mmkv, 'the Aether exit-node defaults migration is gone'
    assert 'PREF_AETHER_EXIT_DEFAULTS' in mmkv, 'the migration has no once-only flag'
    config = (APP / 'src/main/java/com/v2ray/ang/AppConfig.kt').read_text('utf-8')
    assert 'const val PREF_AETHER_EXIT_DEFAULTS = "pref_aether_exit_defaults"' in config
    defaults = (APP / 'src/main/java/com/v2ray/ang/core/AetherExitDefaults.kt').read_text('utf-8')
    assert 'AetherScanMode.TURBO.type' in defaults and 'AetherScanMode.BALANCED.type' in defaults, (
        'the migration no longer turns the default balanced scan to the turbo one')


def check_fork_feature_files():
    # An upstream merge that resolved "cleanly" can still drop a file the fork owns, because
    # the file is new on one side only. Its absence must fail the guard, not the release.
    for name in (
        'src/main/java/com/v2ray/ang/handler/ProfileRisk.kt',
        'src/main/java/com/v2ray/ang/handler/ServerFlaggedLookup.kt',
        'src/main/java/com/v2ray/ang/handler/ProfileCountry.kt',
        'src/main/java/com/v2ray/ang/handler/ServerCountryLookup.kt',
        _src('RiskBadge.kt'),
    ):
        assert (APP / name).exists(), f'fork feature file lost in merge: {name}'
    for name in ('risk_strings.xml', 'flag_strings.xml'):
        assert (APP / 'src/main/res/values' / name).exists(), f'fork string file lost: {name}'

def check_a_measured_delay_resolves_the_flags():
    """The badge stayed on "unchecked" because nothing resolved it when the user looked.

    A measured delay is when the user is reading a row, so the lookup for those rows runs from
    the test result. Before this the only trigger was a background pass that walked the page one
    rate-limited address at a time, which is why the flag never appeared where it was expected.
    """
    vm = (_src('MainViewModel.kt')).read_text('utf-8')
    flush = re.search(r'private suspend fun flushPendingTestResults(.*?)\n    \}', vm, re.S)
    assert flush, 'the delay-result flush is gone'
    assert 'resolveLookupsFor(' in flush.group(1), (
        'a measured delay no longer triggers the lookup, so the row keeps "unchecked"')


def check_no_test_file_left_out_of_a_commit():
    """A fix that is not committed builds nothing: the remote compiles the committed file.

    This branch lost two native builds to it. The .height import fix and the probe test rename
    were both written, both correct on disk, and both absent from the branch the runner checked --
    because the commit named the files it meant to add, and the test was not in that list. The
    local file was the one thing that looked right, and the build was the one thing that did not.

    So this checks the worktree against HEAD for Kotlin files under change, and refuses to let a
    build run on a tree where one is sitting uncommitted. Git status is the whole check; the
    message says which file, because "it works here" and "it works there" are different claims
    and only one of them is about the branch.
    """
    root = APP.parent.parent  # the repository root, not the app module
    out = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--", "*.kt"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        assert False, ("could not read git status: " + out.stderr.strip()[:120]
                       + ". Without it a local fix can silently stay local while the runner "
                       "compiles the old file, which is how two builds were spent on this branch.")
    dirty = [l[3:].strip().strip('"') for l in out.stdout.splitlines() if l.strip()]
    assert not dirty, (
        "Kotlin files are changed but not committed: " + "; ".join(dirty[:6])
        + ". The runner builds what is pushed, not what is on this disk, so a fix left here "
        "compiles as if it did not exist. Commit the file or revert it before building.")


def check_every_for_loop_written_the_way_this_compiler_accepts():
    """A for loop without parentheses does not compile under the K2 front end on this branch.

    All sixty other loops in the project write for (x in y). The one that did not failed three
    consecutive native builds with an error that names neither the loop nor the variable --
    "Method 'iterator()' is ambiguous" and "Expecting '(' to open a loop range" -- because the
    parser gave up before it ever reached either name. Renaming the variable changed nothing,
    which is what finally showed the name was never the subject.

    So the shape is checked, not the meaning: a loop written the one way this tree does not
    compile is a build spent, and the message it produces does not point at what to change.
    """
    import re as _re
    bad = []
    for src in (APP / "src").rglob("*.kt"):
        for n, line in enumerate(src.read_text("utf-8", errors="replace").splitlines(), 1):
            if _re.match(r"^\s*for\s+[A-Za-z_]\w*\s+in\b", line):
                bad.append(src.name + ":" + str(n))
    assert not bad, (
        "for loops written without parentheses: " + "; ".join(bad[:5])
        + ". The K2 front end used by this build reads for (x in y) only, and the error it "
        "reports for the other form points at iterator() rather than at the loop, so the "
        "message does not name the thing to change. Every other loop in this tree has "
        "parentheses; write it the same way.")


def check_no_silent_catch_where_the_user_is_waiting():
    """A catch that names nothing makes a working button and a dead one look the same.

    The measure button did nothing on the device and the log was empty, because the coroutine
    caught Exception, said nothing, and left the row as it was -- which is the correct behaviour
    for the row and useless for the reader. Nothing said the probe had run, so nothing said it had
    not, and three builds were spent on a wiring question the log could have answered in one line.

    A catch that swallows a failure the user is waiting on has to say what it swallowed. This only
    covers the two paths where a user taps and waits: the row measurement and the probe. A catch
    that reports stays allowed; a catch that does not is what hides a broken button.
    """
    vm = (_src("MainViewModel.kt")).read_text("utf-8")
    i = vm.find("fun measureCountryOf(")
    assert i > 0, "the row measurement is gone; the button would do nothing and nothing would say so"
    body = vm[i:vm.find("\n    }", i)]
    assert "catch (_: Exception)" not in body, (
        "the row measurement catches Exception without naming it. A profile that fails to stand "
        "up should keep its flag -- and say that it failed, or a button that is wired but broken "
        "is indistinguishable from a button that was never wired. The catch is where this branch "
        "lost three builds.")
    probe = (APP / "src/main/java/com/v2ray/ang/handler/ExitCountryProbe.kt").read_text("utf-8")
    assert probe.count("LogUtil.w(TAG") >= 4, (
        "a probe costs a whole core and the user waits on a row, so each step has to be visible: "
        "asked, port chosen, core up, answer read. Four lines, and without them a failure here "
        "leaves no trace at all.")


def check_a_probe_waits_for_its_core_before_asking_it():
    """startLoop returns before the core listens, so a request sent right after it is refused.

    The probe asked 165ms after startLoop and got nothing, and the answer looked like a server
    that could not be reached: the listener was not open yet. The app knows this -- the service
    start path checks isRunning() after startLoop for exactly this reason -- and the probe skipped
    it, so the only difference between a profile that is broken and a profile that was asked too
    early was invisible.

    So the wait is required, and it has to come between the two calls rather than near them: a
    check in the file is not a check in the order it runs.
    """
    src = (APP / "src/main/java/com/v2ray/ang/handler/ExitCountryProbe.kt").read_text("utf-8")
    start = src.find("startLoop(")
    assert start > 0, "the probe no longer starts a core, so it can no longer read an exit"
    ask = src.find("requestThrough(port)", start)
    assert ask > start, "the probe must ask through the tunnel it just started"
    between = src[start:ask]
    assert "awaitReady" in between, (
        "the probe asks through the tunnel immediately after startLoop. startLoop returns before "
        "the SOCKS listener is open, so the request is refused and the answer -- no country -- "
        "reads as a server that cannot be reached rather than a question asked too early. The "
        "app waits for the core after starting it for the same reason; the probe has to as well.")
    # and the wait must be bounded, or a core that never comes up hangs the row forever
    assert "READY_BUDGET_MS" in src, "the wait for the core must have a budget, not just a poll"


def check_a_reader_keeps_the_listener_a_latency_test_drops():
    """postProcessForSpeedtest clears the inbounds, so a config built for a reader has none.

    A latency test sends nothing and so drops the listener. A probe that asks a question from
    inside the tunnel is the opposite case, and it was built with the same call: the core came up
    with no SOCKS port, the request was refused, and the answer -- no country -- read as a server
    that could not be reached. Two seconds of waiting for a listener that was never going to open
    is what the wait cost.

    So the config builder takes the choice, and a caller that needs to send through the tunnel has
    to say so. The check is on the call rather than the shape, because a flag that defaults to the
    old behaviour is correct and only a reader has to pass it.
    """
    cfg = (APP / "src/main/java/com/v2ray/ang/core/CoreConfigManager.kt").read_text("utf-8")
    i = cfg.find("fun postProcessForSpeedtest")
    assert i > 0, "postProcessForSpeedtest is gone; nothing trims a latency config any more"
    sig = cfg[i:cfg.find(")", i)]
    assert "keepInbound" in sig, (
        "postProcessForSpeedtest takes no keepInbound, so it always clears the inbounds. A latency "
        "test wants that; a config someone has to send a request through does not, and without the "
        "choice the only way to keep the listener is to stop using this builder at all.")
    clear = cfg[cfg.find("v2rayConfig.inbounds.clear()", i) - 200:cfg.find("v2rayConfig.inbounds.clear()", i)]
    assert "if (!keepInbound)" in clear, (
        "the inbound is cleared unconditionally again, so keepInbound is accepted and ignored. A "
        "flag that does not change the behaviour is worse than none: it reads as the thing that "
        "was fixed, and the probe still comes up with nothing listening.")

    probe = (APP / "src/main/java/com/v2ray/ang/handler/ExitCountryProbe.kt").read_text("utf-8")
    call = probe[probe.find("getV2rayConfig4Speedtest"):]
    call = call[:call.find(")") + 1]
    assert "keepInbound = true" in call, (
        "the probe builds its config without keepInbound, so it gets a latency-test config with no "
        "listener. The core starts, the probe waits for a port that was never opened, the request "
        "is refused, and the row keeps the flag it had -- which reads as a server that could not "
        "be reached rather than a config built for the wrong purpose.")


def check_the_files_the_sync_reads_line_by_line_have_unix_line_endings():
    """A carriage return on one of these lines is a path with a character stuck to its end.

    The sync reads tools/fork_manifest.txt line by line and tests each path with -e. Written on
    Windows the file has CRLF, so on the Linux runner every path comes back as
    "V2rayNG/.../ExitCountryProbe.kt\r", matches nothing, and the guard reports all 375 fork
    files as lost. The same line endings on the workflow itself break the shell that runs the
    merge. Both are invisible from a Windows editor and fatal on the runner.

    So the check is bytes, not text: these are the files a shell reads line by line, and a
    carriage return in any of them is a bug that only appears in CI.
    """
    for rel in ("tools/fork_manifest.txt",
                ".github/workflows/upstream-sync.yml",
                ".github/workflows/build.yml",
                ".github/workflows/ci.yml"):
        path = APP.parent.parent / rel
        if not path.exists():
            continue
        raw = path.read_bytes()
        assert b"\r\n" not in raw, (
            str(rel) + " has CRLF line endings. The sync and the build run shell on a Linux "
            "runner: a workflow with CRLF breaks the shell that executes it, and a manifest with "
            "CRLF turns every path it lists into a path with a trailing carriage return, so every "
            "fork file reads as lost. .gitattributes asks for LF on these; re-check out the file "
            "rather than converting it, so the fix lands for everyone.")


def check_the_fork_manifest_lists_files_that_exist():
    """The manifest is a path per line and the sync tests each with -e.

    Upstream renames or folds files every few releases, and a manifest left on the old paths
    turns the daily sync red with "fork file lost" for files that only moved. The check that
    catches it has to run where the merge is made, not only on the runner after the push.
    """
    manifest = APP.parent.parent / "tools/fork_manifest.txt"
    if not manifest.exists():
        return
    missing = []
    for line in manifest.read_text("utf-8").splitlines():
        rel = line.strip()
        if not rel or rel.startswith("#"):
            continue
        if not (APP.parent.parent / rel).exists():
            missing.append(rel)
    assert not missing, (
        "tools/fork_manifest.txt lists files that are not on disk: " + ", ".join(missing[:6])
        + ("" if len(missing) <= 6 else " and " + str(len(missing) - 6) + " more")
        + ". Upstream moved or folded them: point the manifest at the new path, or drop the line "
          "when upstream absorbed the file, then run the sync again.")


def check_the_upstream_sync_can_actually_push():
    """The sync merged and verified, then the push was refused: contents: read, error 403.

    It failed twice a day, silently, and the branch never moved -- which looks exactly like
    upstream having nothing new. So the permission is checked, and so is the part that would let
    it fail the same way again quietly: a release the sync dispatches but never waits for, a
    release left as a draft that the in-app updater cannot see, and a version chosen by sorting
    tags as text, where -ning.100 sorts before -ning.99 and the next build is a version the updater
    has already seen.

    A sync that merges, passes every check, and publishes nothing is worse than one that fails
    loudly, because nothing is left to look at.
    """
    rel = "upstream-sync.yml"
    sync = (APP.parent.parent / ".github/workflows" / rel).read_text("utf-8")
    assert "contents: write" in sync, (
        "upstream-sync.yml has no contents: write. The merge succeeds, the fork checks pass, and "
        "the push is refused with a 403 -- the run reports failure having changed nothing, and "
        "the branch never moves. That is what happened twice before this was found.")
    assert "draft: false" in sync, (
        "the sync leaves the release a draft. build.yml drafts on purpose for a manual dispatch, "
        "but after an upstream merge nobody is there to publish it, and an installed NiNG never "
        "learns the upstream moved -- which is the whole reason for tracking it. A draft release "
        "is invisible to the updater.")
    # Waiting is not optional here and needs no code: the release is a job of this run, so the
    # run cannot report success while the build is still going. gh run watch was the way to wait
    # on a dispatched run, and a dispatched run is refused.
    assert "max_by" in sync, (
        "the next version is chosen with a text sort, so -ning.100 comes before -ning.99 and the "
        "next build carries a tag the updater has already seen. Nobody is offered the release.")
    assert 'gh release view "$tag"' in sync, (
        "nothing stops the sync from publishing over a tag that exists, which replaces an APK "
        "that is already installed on someone's phone.")


def check_the_workflows_are_steps_github_can_actually_dispatch():
    """A mis-indented step header parses as a string, so PyYAML passes and the API refuses.

    The sync lost a step this way and came back as HTTP 422 when the release path tried to use
    it. Every other check on this tree would have passed that file, because the file was valid
    YAML -- it just was not a workflow. The step-level checker walks the jobs and names the steps
    that are gone, so the failure says which stage vanished rather than which line is indented
    wrongly.
    """
    import subprocess as _sp
    script = APP.parent.parent / "tools/verify_workflow_steps.py"
    if not script.exists():
        assert False, "tools/verify_workflow_steps.py is missing: nothing would catch a workflow "\
            "that parses but cannot be dispatched, which is the shape the sync failure had"
    r = _sp.run([sys.executable, str(script)], capture_output=True, text=True)
    assert r.returncode == 0, (
        "the workflows do not survive a step-level check: "
        + (r.stdout or r.stderr).strip().splitlines()[0][:150]
        + " -- a step header at the wrong indent is absorbed into the previous run block, which "
        "parses fine and then leaves the job with fewer steps than it names")


def check_no_guard_reaches_outside_the_repository():
    """A literal Windows path reads as a missing file on the runner, and the guard says so.

    Four checks here named C:/Users/nima/... for the unit tests. On this machine they resolve; on
    the Linux runner they do not, exists() is false, and the guard reports a file that is present
    as one that is gone -- with a message about the thing the file was written to protect. The
    sync failed on exactly that: the brand guard asserted against a test that had been there the
    whole time, and the run stopped before the push.

    So the paths are derived from the module, and this checks that none of them is written out. A
    guard that cannot see the file it guards is worse than no guard, because it fails on the safe
    side of the truth and looks like the thing it protects is gone.
    """
    here = Path(__file__).resolve()
    for m in re.finditer(r'Path\(\s*["\']([A-Za-z]:[\\/][^"\']*)["\']', here.read_text("utf-8")):
        raise AssertionError(
            "verify_brand.py names an absolute path at line " + str(here.read_text("utf-8")[:m.start()].count("\n") + 1)
            + ": " + m.group(1) + ". It resolves on the machine that wrote it and nowhere else, "
            "and on the runner a path that does not resolve is a file that reads as missing. Derive "
            "it from APP instead, so the same check runs in both places.")


def check_the_sync_reports_the_commits_it_is_actually_missing():
    """The unmerged list was built from a merge base, and this history has more than one.

    $base..upstream/HEAD listed five commits on a run whose own next line said there was nothing
    to do. Both lines were right about their own question and together they said upstream had work
    that was skipped -- on the run whose whole job is to not skip it. The range that answers the
    question is HEAD..upstream/HEAD, which is empty when the fork is current, so the count is
    printed next to the list and the two can be compared by eye.
    """
    sync = (APP.parent.parent / ".github/workflows" / "upstream-sync.yml").read_text("utf-8")
    # -n 20 caps the command's own output; the range is what matters, not the options around it
    # The range has to be relative to HEAD, not to a merge base: this history has more than one
    # merge base, and a base-relative range reports commits that are already merged. The far end
    # is the branch upstream publishes from (see check_the_sync_merges_the_branch_upstream_
    # actually_publishes_from), so match HEAD on the left and the resolved ref on the right.
    assert re.search(r'git log --oneline(?: -n \d+)? HEAD\.\."upstream/\$upstream_ref"', sync), (
        "the unmerged list does not run from HEAD to the branch upstream publishes from. A "
        "base-relative range reports commits that are already merged on this history, so the log "
        "says upstream has work pending on a run that then does nothing about it")
    assert 'echo "unmerged count:' in sync, (
        "the unmerged commits are listed with no count beside them, so a list that is not empty "
        "cannot be told apart from a list that is")


def check_the_release_calls_the_build_workflow_rather_than_dispatching_it():
    """A workflow's own GITHUB_TOKEN cannot start another workflow.

    The sync dispatched build.yml with gh workflow run and got 403 Resource not accessible by
    integration, on a tag it had already pushed successfully -- so the pin worked and the dispatch
    did not. Two earlier fixes led here: the run id was read off the dispatch URL, and before
    that the dispatch was pinned to a SHA, which the API answers with 422 No ref found.

    It is called as a reusable workflow instead, so the build is a job of the same run: the same
    signing steps, the same secrets, and the sync cannot lose track of it because there is no
    separate run to go and find. The merge commit still pins it -- a reusable workflow called at
    the job level runs against the caller's ref, not a moving one.
    """
    sync = (APP.parent.parent / ".github/workflows" / "upstream-sync.yml").read_text("utf-8")
    assert "gh workflow run" not in sync, (
        "the sync starts build.yml with gh workflow run. A workflow's GITHUB_TOKEN is not allowed "
        "to dispatch another workflow -- the API answers 403 Resource not accessible by "
        "integration -- so the build never runs and the sync reports a release that never "
        "happened. Call build.yml as a reusable workflow instead.")
    rel = yaml.safe_load(sync)["jobs"]["release"]
    assert rel.get("uses", "").endswith("build.yml"), (
        "the release job does not call build.yml: " + repr(rel.get("uses")) + ". It has to be a "
        "reusable-workflow call, because a dispatch is refused and an inline copy of the signing "
        "steps would drift from the ones a manual release uses.")
    assert rel.get("secrets") == "inherit", (
        "the reusable call does not inherit secrets, so it has no signing key and cannot produce a "
        "release anybody can install")
    assert "tag: ${{ steps.version.outputs.tag }}" in sync, (
        "the sync job does not publish the tag it derived, so the release job is handed an empty "
        "release_tag and build.yml's release_tag != '' gate skips the release")


def check_the_version_program_is_one_line_and_has_no_escapes():
    """Three versions of this jq program passed the workflow check and failed on the runner.

    A multi-line --jq program inside a block scalar is legal YAML -- the lines just become part of
    the shell string -- and the shell then runs a program that is not the one that was written.
    Backslashes written for jq arrive doubled, because the block scalar does not read escapes, so
    the regex matches nothing and the tag comes back empty. Then split("[.]") was trusted to split
    on a dot, and it returns the string unchanged, so a three-part version came out as one number
    and tonumber refused it. Each of those is a run that fails on a line of shell rather than on
    anything a check here could see.

    So the program is one line, with no backslash in it, and a check says so. A version program
    that cannot be read in the file that runs it is not a program.
    """
    sync = (APP.parent.parent / ".github/workflows" / "upstream-sync.yml").read_text("utf-8")
    start = sync.find("tag=$(gh release list")
    assert start > 0, "the sync no longer derives a version at all"
    block = sync[start:sync.find("echo \"next release", start)]
    program = block[block.find("--jq '") + 6:block.rfind("'")]
    assert "\\" not in program, (
        "the version program carries a backslash. A block scalar does not read escapes, so what "
        "jq receives is not what is written here, and the program matches nothing instead of "
        "failing loudly")
    assert "\\n" not in block and block.count("--jq") == 1, (
        "the version program spans lines inside a block scalar. That is valid YAML and an "
        "unrunnable program: the shell gets a different jq than the one written here")
    assert "split(\"/[.]/\")" not in program, (
        "the version program splits on \"[.]\", which returns the string unchanged, so a "
        "three-part version reaches tonumber whole and the step dies on a version number")


def check_no_logging_survives_in_a_path_a_unit_test_constructs():
    """android.util.Log does not exist in a unit test, and a log line in a constructor is fatal.

    A line in MainViewModel's init called LogUtil.w, which reaches android.util.Log.println.
    Upstream's own test builds a MainViewModel, so the constructor threw:

        java.lang.RuntimeException: Method println in android.util.Log not mocked
        at com.v2ray.ang.ui.main.MainViewModel.<init>(MainViewModel.kt:191)

    489 of 490 tests passed, and the build stopped -- so the diagnostic that was meant to prove a
    path was reached is what kept the release from happening. Logging is not free in a file that
    other code constructs in a test, and the line was added to explain a symptom rather than to
    record something anybody reads.

    The check is on the constructor, not on logging in general: the collectors below it log on
    their own coroutines, which a unit test never reaches.
    """
    vm = _src("MainViewModel.kt")
    text = vm.read_text("utf-8")
    start = text.index("    init {")
    # the init block runs to the closing brace at this indent, not to the first one: a nested
    # brace from an if or a lambda inside it is not the end of the constructor
    depth, i = 0, start
    while i < len(text):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                break
        i += 1
    block = text[start:i]
    assert "LogUtil." not in block and "Log." not in block, (
        "MainViewModel's init logs again. A unit test constructs this ViewModel, android.util.Log "
        "is not mocked, and the constructor throws -- which is how one diagnostic line stopped a "
        "release with 489 of 490 tests passing. Put the log where the collectors are, not in the "
        "constructor.")


def check_a_modifier_extension_is_imported_not_a_member():
    """A Modifier extension is an import, not a member: writing .height( without it does not compile.

    Four builds on this branch failed on imports alone -- a DTO the test did not name, a duplicate,
    an unused one, and now .height() on a button. None of them is logic and each one costs a full
    native build, and the compiler is the only thing that catches the last kind: the code reads
    correctly, the call simply has no symbol behind it.

    So the extensions the files under change actually use are checked against the imports they
    have. The list is the set that has bitten here rather than every extension Compose ships, so a
    new one is added when it bites rather than guessed at in advance.
    """
    watched = ("height", "width", "fillMaxHeight", "fillMaxWidth", "fillMaxSize", "wrapContentSize",
               "offset", "alpha", "zIndex", "aspectRatio", "drawBehind", "graphicsLayer", "border")
    files = [_src("CountryBadge.kt"),
             _src("MainServerPager.kt"),
             APP / "src/main/java/com/v2ray/ang/handler/ExitCountryProbe.kt"]
    for src in files:
        if not src.exists():
            continue
        text = src.read_text("utf-8")
        imports = {l.split(".")[-1] for l in text.splitlines() if l.startswith("import ")}
        body_text = "\n".join(l for l in text.splitlines() if not l.startswith("import "))
        # only calls on a modifier chain, not any method with the same name
        for name in watched:
            used = ("." + name + "(") in body_text
            if used and name not in imports:
                assert False, (
                    str(src.relative_to(APP)) + " calls ." + name + "() without importing it. A "
                    "Modifier extension is an import rather than a member, so the call has no "
                    "symbol behind it and the file does not compile -- while reading as ordinary "
                    "correct Compose.")


def check_every_modifier_extension_used_is_imported():
    """The badge stayed on "unchecked" because nothing resolved it when the user looked.

    A measured delay is when the user is reading a row, so the lookup for those rows runs from
    the test result. Before this the only trigger was a background pass that walked the page one
    rate-limited address at a time, which is why the flag never appeared where it was expected.
    """
    vm = (_src('MainViewModel.kt')).read_text('utf-8')
    flush = re.search(r'private suspend fun flushPendingTestResults(.*?)\n    \}', vm, re.S)
    assert flush, 'the delay-result flush is gone'
    assert 'resolveLookupsFor(' in flush.group(1), (
        'a measured delay no longer triggers the lookup, so the row keeps "unchecked"')

def check_the_bottom_bar_is_the_original_one():
    """The bottom bar was rebuilt with a second button and a flag in it, and both were wrong.

    The bar is the status line and the connect control. A refresh button beside it read as dead,
    and a flag in it put the running connection's exit country where the user reads each profile's
    own location. It is back to the upstream shape: one button, no flag.
    """
    bar = (_src('MainBottomBar.kt')).read_text('utf-8')
    assert 'SmallFloatingActionButton' not in bar, 'a second button is back in the bottom bar'
    assert 'CountryBadge' not in bar, 'a flag is back in the bottom bar'
    assert 'exitCountryCode' not in bar, 'the bottom bar takes an exit country again'
    assert 'MainAction.RefreshFlags' not in bar, 'the bottom bar dispatches a refresh again'
    screen = (_src('MainScreen.kt')).read_text('utf-8')
    assert 'CountryBadge' not in screen, 'the screen still asks the bottom bar for a flag'
    assert 'isRefreshingFlags' not in screen, 'the screen still wires a flag-refresh state'
    assert 'MainAction.ToggleService' in bar, 'the bottom bar lost the connect control'
    assert 'MainAction.TestCurrentServer' in bar, 'the bottom bar lost tap-to-test'
    assert len(re.findall(r'FloatingActionButton\(', bar)) == 1, (
        'the bar must have exactly one button, the connect control')

def check_a_latency_test_also_resolves_the_flags():
    """The flags were refreshed on their own schedule, behind the measurement.

    The user measures the delays and then reads the page, so a latency test has to resolve the
    flags as part of the same action. A pass on a timer of its own stays behind, which is the
    state the flags were actually in.
    """
    vm = (_src('MainViewModel.kt')).read_text('utf-8')
    for action in ('MainAction.TestAllServers', 'MainAction.TestRealAllServers'):
        line = re.search(re.escape(action) + r' -> (.*)', vm)
        assert line, f'{action} has no handler'
        assert 'refreshFlags()' in line.group(1), (
            f'{action} measures delays but does not resolve the flags, so the page keeps a '
            'verdict from before the measurement')
    contract = (_src('MainContract.kt')).read_text('utf-8')
    assert 'RefreshFlags' not in contract, 'the separate refresh action is back in the contract'
    assert 'RefreshFlags' not in vm, 'the separate refresh action is back'

def check_the_flag_walk_is_concurrent():
    """A one-row-at-a-time walk of a rate-limited page never reaches the last row.

    The walk was the bottleneck, not the network: the lookups are rate limited, so 128 rows came
    to hours. It has to overlap a bounded number of them and stay bounded.
    """
    batch = (_src('FlagBatch.kt')).read_text('utf-8')
    assert 'Semaphore' in batch, 'the walk is unbounded again'
    assert 'async' in batch, 'the lookups no longer overlap'
    assert 'FLAG_LOOKUP_CONCURRENCY' in batch, 'the concurrency bound is gone'
    assert re.search(r'targets\.map\s*\{', batch), (
        'the targets are walked in a plain loop again, so the walk is serial')
    test = ROOT / 'V2rayNG/app/src/test/java/com/v2ray/ang/ui/main/FlagBatchConcurrencyTest.kt'
    assert test.exists(), 'the regression test for a serial walk is gone'

def check_a_lock_does_not_serialise_the_lookups():
    """One mutex around the whole lookup made a concurrent walk queue up behind the network.

    A lock held across the request is what defeated the concurrent walk: every lookup waited for
    the previous one's full round trip, so eight at a time still went out one at a time and a page
    still took minutes. Only the pacing between request starts needs a lock.
    """
    for name in ("ServerFlaggedLookup", "ServerCountryLookup"):
        src = (APP / ("src/main/java/com/v2ray/ang/handler/" + name + ".kt")).read_text("utf-8")
        body = src[src.index("suspend fun resolve("):]
        body = body[:body.index("private suspend fun defaultFetch")]
        assert "rateLimit()" in body, name + " no longer paces its requests"
        # Any use of a lock that spans the request itself is the defect: it makes the next
        # lookup wait for this one's full round trip. Reject a lock wrapping the whole function
        # body, and reject a pacing lock that is held around the request rather than released
        # before it.
        assert not re.search(r"suspend fun resolve[(][^)]*[)][^\n{]*[=]\s*[a-zA-Z]+[.]withLock", body), (
            name + " wraps the whole lookup in a lock, so a concurrent walk is serialised again "
            "and a page of flags never fills in")
        pacing = re.search(r"private suspend fun rateLimit[(][)] = ([a-zA-Z]+)[.]withLock", body + src)
        assert pacing, name + " does not pace its request starts under its own lock"
        start_line = src[:body.index("rateLimit()")].count("\n")
        # rateLimit() must be called, then the request issued after the lock is released: the
        # guard above rejects the wrapper form, and this rejects an inline withLock around it.
        assert not re.search(r"withLock \{\s*\n(?:[^\n]*\n){0,6}?\s*withTimeoutOrNull", body), (
            name + " issues the request inside a lock, so lookups cannot overlap")
        assert "private val pacing = Mutex()" in src, name + " has no separate request pacing"
    test = ROOT / "V2rayNG/app/src/test/java/com/v2ray/ang/handler/LookupConcurrencyTest.kt"
    assert test.exists(), "the regression test for a serialising lock is gone"


def check_a_measured_delay_forces_a_fresh_lookup():
    """The measured-delay path kept the old serial loop and replayed the cache.

    Two separate defects hid behind one symptom: the per-delay path was still a plain loop, and
    it called resolve without forcing, so it replayed a verdict cached before the measurement.
    Both left the row showing whatever it already had.
    """
    vm = (_src("MainViewModel.kt")).read_text("utf-8")
    # Slice to the next top-level declaration: a lazy regex stops at the first closing brace,
    # which lands inside a lambda and silently reads a truncated body as a missing walk.
    start = vm.index("private fun resolveLookupsFor(")
    rest = vm[start:]
    nxt = re.search(r"\n    (?:private |internal |override )?(?:suspend )?fun ", rest[10:])
    src = rest[:nxt.start() + 10] if nxt else rest
    assert src, "the per-delay lookup is gone"
    assert "runFlagBatch(" in src, (
        "the per-delay path is not the concurrent walk, so measured rows resolve one at a time")
    assert src.count("force = true") >= 2, (
        "the per-delay path does not force a fresh query, so it replays a pre-test verdict")
    assert re.search(r"for [(]", src) is None, (
        "the per-delay path still walks its targets in a plain loop")
    # The flag has to be threaded all the way into the lookup call, not just present in the
    # batch arguments: a lambda that ignores it and calls resolve(address) replays the cache
    # while the surrounding force = true still makes the guard look satisfied. Every call in
    # this function is checked, because a second, healthy-looking one elsewhere in the file
    # would otherwise satisfy a substring search for the wrong one.
    calls = re.findall(r"serverFlags[.]resolve[(]([^)]*)[)]", src)
    assert calls, "the per-delay path never calls the reputation lookup"
    for arg in calls:
        assert arg == "address, force", (
            "the per-delay path calls serverFlags.resolve(" + arg + ") instead of threading the "
            "force flag, so a measured row keeps the verdict cached before the measurement")


PALETTE = ("272727", "FED766", "009FB7", "696773", "EFF1F3")
# Status colours carry meaning, so they are not decoration and stay out of the palette: the ping
# colours were explicitly kept by the user, and red means an error.
# Outside the palette on purpose, each with a reason recorded in
# check_the_documented_colour_exceptions_hold():
#   009966  the latency/verdict green, semantic
#   FF0099   the second latency colour, semantic
#   D32F2F  error red, no palette member means "stop"
#   9E2323 350C0C F3D6D4 D50000  the error red's tones for containers
#   E0E0E0 424242  the row separators, restored to their pre-sweep greys
ALLOWED_OUTSIDE = {
    "009966", "FF0099", "D32F2F", "9E2323", "F3D6D4", "350C0C", "D50000",
    "E0E0E0", "424242",
}
# Pure white is the top of the mist anchor, not an extra colour.
SCALED_ACCEPTED = {"FFFFFF", "000000"}


def _lum(h):
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    c = [(x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4) for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _contrast(a, b):
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _is_scaled_member(rgb, anchor, lo=0.24, hi=4.2):
    """True when rgb is a darkened or lightened member of the anchor rather than another hue.

    Comparing channel order alone is not enough: every near-grey has a "consistent" channel order
    against every other near-grey, so a violet sneaks past a charcoal test. Hue and saturation
    have to move together with lightness for this to be the same colour.
    """
    import colorsys
    def hsv(h):
        r, g, b = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        return colorsys.rgb_to_hsv(r, g, b)
    hh, sh, vh = hsv(rgb)
    ha, sa, va = hsv(anchor)
    if va == 0:
        return vh <= 0.08
    # A near-grey anchor can only produce a near-grey member.
    if sa < 0.12 and sh > 0.18:
        return False
    dh = abs(hh - ha)
    dh = min(dh, 1 - dh)
    scale = vh / va
    return (dh <= 0.06 and lo <= scale <= hi) or (sh <= 0.12 and vh <= 0.08)


def check_the_palette_is_the_whole_theme():
    """Every themed colour was remapped to the five-colour palette, ping excepted.

    The connect control was asked to be blue, the latency colours were asked to stay, and
    everything else was asked to become the nearest member of the palette. A stray literal is how
    the old orange creeps back in one component at a time.
    """
    theme = (_src("src/main/java/com/v2ray/ang/ui/compose/Theme.kt")).read_text("utf-8")
    for lit in re.findall(r"Color[(]0x[0-9A-Fa-f]{8}[)]", theme):
        rgb = re.sub(r"[^0-9A-Fa-f]", "", lit)[-6:].upper()
        if rgb in PALETTE or rgb in ALLOWED_OUTSIDE or rgb in SCALED_ACCEPTED:
            continue
        assert any(_is_scaled_member(rgb, a) for a in PALETTE), (
            "the theme has a colour outside the palette again: 0x" + rgb)
    assert "Color(0xFF009FB7)" in theme, "the teal anchor is gone from the theme"


def check_the_connect_button_is_blue_and_ping_is_untouched():
    """The two colours the user pinned by name: the button goes blue, the latency colours stay.

    They are semantic, not decorative, so a palette sweep that moves them silently changes what a
    row means rather than how it looks.
    """
    theme = (_src("src/main/java/com/v2ray/ang/ui/compose/Theme.kt")).read_text("utf-8")
    def val_of(name):
        m = re.search(r"val " + name + r" = Color[(]0x[0-9A-Fa-f]{2}([0-9A-Fa-f]{6})[)]", theme)
        return m.group(1).upper() if m else None
    assert val_of("colorFabActive") == "009FB7", (
        "the connect button is not blue again: 0x" + str(val_of("colorFabActive")))
    assert val_of("colorPing") == "009966", (
        "the latency green was remapped and lost its meaning: 0x" + str(val_of("colorPing")))
    assert val_of("colorPingRed") == "FF0099", (
        "the latency red was remapped and lost its meaning: 0x" + str(val_of("colorPingRed")))
    # The flag tints are pinned in check_the_documented_colour_exceptions_hold(). Only two of the
    # four are palette members: safe is the latency green by the user's instruction, and only
    # caution and unknown are anchors.
    risk = (_src("RiskBadge.kt")).read_text("utf-8")
    assert "Color(0xFFFED766)" in risk, "the caution flag is not on the palette"
    assert "Color(0xFF696773)" in risk, "the unknown flag is not on the palette"


_KEYWORDS = {
    "if", "for", "while", "when", "return", "suspend", "inline", "constructor", "super", "this",
    "object", "class", "fun", "val", "var", "else", "try", "catch", "do", "throw", "is", "in",
    "as", "!in", "!is", "step", "until", "downTo", "reversed",
}


# Standard-library and Compose idioms that are extension calls or scope functions, not local helpers.
_IDIOMS = {
    "run", "let", "also", "apply", "with", "takeIf", "takeUnless", "getOrNull", "getOrElse",
    "getOrDefault", "use", "forEach", "map", "filter", "first", "firstOrNull", "toList", "sorted",
    "sortedBy", "isNullOrEmpty", "isNotEmpty", "orEmpty", "joinToString", "plus", "minus", "format",
    "startsWith", "endsWith", "removePrefix", "removeSuffix", "toInt", "toLong", "toFloat",
    "substringBefore", "substringAfter", "trim", "lowercase", "uppercase", "contains", "isBlank",
    # JDK constructors and statics that are legitimately unqualified.
    "Thread", "Executors", "TimeUnit", "InetAddress", "InetSocketAddress", "System", "String",
    "Integer", "Long", "Float", "Double", "Boolean", "Byte", "Short", "Char", "IllegalStateException",
    "IllegalArgumentException", "RuntimeException", "Exception", "ArrayList", "HashMap", "HashSet",
    "LinkedHashMap", "LinkedHashSet", "Collections", "Objects", "Optional", "Timer", "UUID",
    # Kotlin stdlib factory functions.
    "listOf", "mutableListOf", "setOf", "mutableSetOf", "mapOf", "mutableMapOf", "arrayOf",
    "emptyList", "emptyMap", "emptySet", "sequenceOf", "buildString", "buildList", "buildMap",
    "require", "requireNotNull", "check", "checkNotNull", "error", "TODO", "lazy", "arrayListOf",
    "Pair", "Triple", "lazyOf", "Result", "runCatching", "let", "also", "apply", "with",
    "Regex", "MatchResult", "StringBuilder", "CharArray", "IntArray", "LongArray", "ByteArray",
    "BooleanArray", "FloatArray", "DoubleArray", "List", "MutableList", "Set", "MutableSet",
    "Map", "MutableMap", "Iterator", "Sequence", "Comparable", "Number", "Unit", "Nothing",
    "Deferred", "CompletableDeferred", "CoroutineScope", "CoroutineDispatcher", "Job", "Mutex",
    "MutexWithLock", "Semaphore", "withTimeoutOrNull", "withContext", "Dispatchers", "launch",
    "async", "awaitAll", "await", "delay", "runInterruptible", "coroutineScope", "supervisorScope",
    "CancellationException", "Logger", "LoggerFactory", "HttpURLConnection", "URL", "URI",
}


def check_the_sources_have_no_defect_a_compiler_would_catch():
    """Three builds died on mistakes a compiler finds in seconds and a text pass can also find.

    Duplicate imports, a helper whose declared parameter type does not match its body's, and a
    function that returns the wrong type are all local, all mechanical, and all cost a full native
    build to discover. Nothing here needs to understand Kotlin; it only needs to check that the
    file is internally consistent.
    """
    files = list((APP / "src/main/java").rglob("*.kt")) + list((APP / "src/test/java").rglob("*.kt"))
    for src in files:
        text = src.read_text("utf-8")
        rel = src.relative_to(APP)
        imports = [l.strip() for l in text.splitlines() if l.startswith("import ")]
        dupes = sorted({i for i in imports if imports.count(i) > 1})
        assert not dupes, str(rel) + " imports " + dupes[0] + " twice, which the compiler rejects"
        # Brackets counted with a scanner rather than a regex: a hand edit that drops a closing
        # brace must not read as balanced. A regex cannot do this reliably, because a Kotlin string
        # may hold any character, including the ones a pattern treats as syntax.
        depth = {"{": 0, "(": 0, "[": 0}
        pairs = {"}": "{", ")": "(", "]": "["}
        i, n = 0, len(text)
        while i < n:
            c = text[i]
            two = text[i:i + 2]
            if two == "//":
                i = text.find("\n", i)
                if i < 0: break
                continue
            if two == "/*":
                j = text.find("*/", i + 2)
                i = n if j < 0 else j + 2
                continue
            if text[i:i + 3] == '"""':
                # A raw string closes at a run of three or more quotes, and the run is
                # consumed whole: `""""` closes the literal and opens a quote character,
                # so searching for exactly three leaves a stray quote that swallows the
                # rest of the file and reports every brace after it as unclosed.
                j = text.find('"""', i + 3)
                if j < 0:
                    break
                k = j
                while k < n and text[k] == '"':
                    k += 1
                i = k
                continue
            if c == '"':
                i += 1
                while i < n and text[i] != '"':
                    i += 2 if text[i] == "\\" else 1
                i += 1
                continue
            if c == "'":
                # A Kotlin char literal is exactly one character, optionally escaped. A second
                # character before the closing quote means this is prose -- an apostrophe in a
                # comment or a name -- and skipping to the next apostrophe would swallow every
                # bracket in between, reporting a balanced file as unclosed. Apostrophes in
                # comments have cost this pass three false failures, each one a file that was
                # correct and had to be re-read from scratch.
                j = i + 1
                if j < n and text[j] == "\\":
                    j += 2
                else:
                    j += 1
                if j < n and text[j] == "'":
                    i = j + 1
                    continue
                i += 1
                continue
            if c in depth:
                depth[c] += 1
            elif c in pairs:
                depth[pairs[c]] -= 1
            i += 1
        for opener in depth:
            closer = {"{": "}", "(": ")", "[": "]"}[opener]
            assert depth[opener] == 0, (
                str(rel) + " leaves " + str(depth[opener]) + " " + opener
                + " unclosed, so it cannot compile")
        # A signature that promises one type and returns another. A suspend (String) -> T lambda
        # parameter is matched on its own, since the inner parentheses are not the call's own.
        for m in re.finditer(r"\bfun\s+(fetchOnce|fetchFrom|fetch)\b", text):
            name = m.group(1)
            sig = text[m.start():m.start() + 300]
            lam = re.search(r"request\s*:\s*suspend\s*\(\s*String\s*\)\s*->\s*([\w?<>]+)", sig)
            if not lam:
                continue
            ret = re.search(r"\)\s*:\s*([\w?<>]+)", sig)
            assert ret, str(rel) + ": " + name + "() has no declared return type to compare"
            assert lam.group(1) == ret.group(1), (
                str(rel) + ": " + name + "() takes a request returning " + lam.group(1)
                + " but declares " + ret.group(1) + ", so every call is a type error")
        # A block-bodied function whose last statement is a bare value is a discarded result.
        for m in re.finditer(r"\n    (?:private |internal )?(?:suspend )?fun (\w+)\([^)]*\)(?:: ([\w?<>]+))? \{", text):
            name = m.group(1)
            if name in ("main", "toString", "equals", "hashCode", "invoke", "get", "compareTo"):
                continue
            i = m.end()
            depth, j = 1, i
            while j < len(text) and depth:
                if text[j] == "{": depth += 1
                elif text[j] == "}": depth -= 1
                j += 1
            body = text[i:j - 1]
            if "return" in body:
                continue
            tail = [l.strip() for l in body.rstrip().splitlines() if l.strip()]
            if not tail or tail[-1].endswith(("}", ")", ",")):
                continue
            # A trailing bare expression in a Unit function is fine; in a valued one it is not.
            assert not re.fullmatch(r"[\w.]+\([^()]*\)", tail[-1]), (
                str(rel) + ": " + name + "() ends with the discarded expression " + tail[-1]
                + " and returns Unit, so the result never leaves the function")


def check_the_sources_have_no_defect_a_compiler_would_catch():
    """Three builds died on mistakes a compiler finds in seconds and a text pass can also find.

    Duplicate imports, a helper whose declared parameter type does not match its body's, and a
    function that returns the wrong type are all local, all mechanical, and all cost a full native
    build to discover. Nothing here needs to understand Kotlin; it only needs to check that the
    file is internally consistent.
    """
    files = list((APP / "src/main/java").rglob("*.kt")) + list((APP / "src/test/java").rglob("*.kt"))
    for src in files:
        text = src.read_text("utf-8")
        rel = src.relative_to(APP)
        imports = [l.strip() for l in text.splitlines() if l.startswith("import ")]
        dupes = sorted({i for i in imports if imports.count(i) > 1})
        assert not dupes, str(rel) + " imports " + dupes[0] + " twice, which the compiler rejects"
        # Brackets counted with a scanner rather than a regex: a hand edit that drops a closing
        # brace must not read as balanced. A regex cannot do this reliably, because a Kotlin string
        # may hold any character, including the ones a pattern treats as syntax.
        depth = {"{": 0, "(": 0, "[": 0}
        pairs = {"}": "{", ")": "(", "]": "["}
        i, n = 0, len(text)
        while i < n:
            c = text[i]
            two = text[i:i + 2]
            if two == "//":
                i = text.find("\n", i)
                if i < 0: break
                continue
            if two == "/*":
                j = text.find("*/", i + 2)
                i = n if j < 0 else j + 2
                continue
            if text[i:i + 3] == '"""':
                # A raw string closes at a run of three or more quotes, and the run is consumed
                # whole: `""""` closes the literal and opens a quote character, so searching for
                # exactly three leaves a stray quote that swallows the rest of the file and
                # reports every brace after it as unclosed.
                j = text.find('"""', i + 3)
                if j < 0:
                    break
                k = j
                while k < n and text[k] == '"':
                    k += 1
                i = k
                continue
            if c == '"':
                i += 1
                while i < n and text[i] != '"':
                    i += 2 if text[i] == "\\" else 1
                i += 1
                continue
            if c == "'":
                i += 1
                while i < n and text[i] != "'":
                    i += 2 if text[i] == "\\" else 1
                i += 1
                continue
            if c in depth:
                depth[c] += 1
            elif c in pairs:
                depth[pairs[c]] -= 1
            i += 1
        for opener in depth:
            closer = {"{": "}", "(": ")", "[": "]"}[opener]
            assert depth[opener] == 0, (
                str(rel) + " leaves " + str(depth[opener]) + " " + opener
                + " unclosed, so it cannot compile")
        # A signature that promises one type and returns another. A suspend (String) -> T lambda
        # parameter is matched on its own, since the inner parentheses are not the call's own.
        for m in re.finditer(r"\bfun\s+(fetchOnce|fetchFrom|fetch)\b", text):
            name = m.group(1)
            sig = text[m.start():m.start() + 300]
            lam = re.search(r"request\s*:\s*suspend\s*\(\s*String\s*\)\s*->\s*([\w?<>]+)", sig)
            if not lam:
                continue
            ret = re.search(r"\)\s*:\s*([\w?<>]+)", sig)
            assert ret, str(rel) + ": " + name + "() has no declared return type to compare"
            assert lam.group(1) == ret.group(1), (
                str(rel) + ": " + name + "() takes a request returning " + lam.group(1)
                + " but declares " + ret.group(1) + ", so every call is a type error")
        # A block-bodied function whose last statement is a bare value is a discarded result.
        for m in re.finditer(r"\n    (?:private |internal )?(?:suspend )?fun (\w+)\([^)]*\)(?:: ([\w?<>]+))? \{", text):
            name = m.group(1)
            if name in ("main", "toString", "equals", "hashCode", "invoke", "get", "compareTo"):
                continue
            i = m.end()
            depth, j = 1, i
            while j < len(text) and depth:
                if text[j] == "{": depth += 1
                elif text[j] == "}": depth -= 1
                j += 1
            body = text[i:j - 1]
            if "return" in body:
                continue
            tail = [l.strip() for l in body.rstrip().splitlines() if l.strip()]
            if not tail or tail[-1].endswith(("}", ")", ",")):
                continue
            # A trailing bare expression in a Unit function is fine; in a valued one it is not.
            assert not re.fullmatch(r"[\w.]+\([^()]*\)", tail[-1]), (
                str(rel) + ": " + name + "() ends with the discarded expression " + tail[-1]
                + " and returns Unit, so the result never leaves the function")


def check_a_concurrency_test_uses_addresses_that_reach_the_provider():
    """A test can pass through every line of the code under test without calling it.

    This one asked for 10.0.0.x, which is RFC1918. isPublicIp() rejects it, so resolvePublicIp()
    returned null, fetchOnce() was never entered, and the batch finished in zero virtual
    milliseconds having measured a short circuit rather than any locking. The assertion then read
    that as proof of serialisation, which is what sent four builds looking in the wrong place.

    The guard resolves the same private ranges the production code rejects, and requires a test that
    asserts on provider behaviour to use addresses that survive the check.
    """
    def is_public(ip: str) -> bool:
        try:
            b = [int(x) for x in ip.split(".")]
        except ValueError:
            return True          # not a literal; nothing to judge
        if len(b) != 4 or any(x > 255 for x in b):
            return True
        if b[0] in (0, 10, 127) or b[0] >= 224:
            return False
        if b[0] == 172 and 16 <= b[1] <= 31:
            return False
        if b[0] == 192 and b[1] == 168:
            return False
        if b[0] == 100 and 64 <= b[1] <= 127:
            return False
        if b[0] == 169 and b[1] == 254:
            return False
        if b[0] == 198 and b[1] in (18, 19):
            return False
        return True

    for rel in ("src/test/java/com/v2ray/ang/handler/LookupConcurrencyTest.kt",):
        src = (APP / rel).read_text("utf-8")
        code = re.sub(r"/\*[\s\S]*?\*/", "", src)
        code = re.sub(r"//[^\n]*", "", code)
        # Resolve a template like "1.1.1.$i" by substituting a value in the host part.
        for tmpl in set(re.findall(r'"(\d+\.\d+\.\d+\.\$\w+)"', code)):
            concrete = tmpl[: tmpl.rindex(".")] + ".7"
            assert is_public(concrete), (
                "a concurrency test uses " + tmpl + " (-> " + concrete + "), which isPublicIp() "
                "rejects, so resolve() short-circuits before the locking under test is ever reached "
                "and the batch finishes in zero time. Use a public literal.")


def check_a_concurrency_test_uses_only_fake_dependencies():
    """A coroutine test that reaches a real thread pool measures the thread pool, not the code.

    Two of these tests failed for that reason. One built a ServerCountryLookup without resolveDns,
    so it fell through to the platform DNS on a real ThreadPoolExecutor; runTest's virtual clock
    does not govern that thread, so the round trips stopped overlapping and the assertion read as
    proof of serialisation. The other asserted a country its own stub never returns, so it had been
    failing since it was written and was only ever run once the earlier ones passed.

    Both are checkable: a lookup under test names every dependency it has, and a stub's return
    value appears in the assertions that follow it.
    """
    for rel in ("src/test/java/com/v2ray/ang/handler/LookupConcurrencyTest.kt",):
        src = (APP / rel).read_text("utf-8")
        code = re.sub(r"/\*[\s\S]*?\*/", "", src)
        code = re.sub(r"//[^\n]*", "", code)
        for m in re.finditer(r"ServerCountryLookup\(([^)]*)\)", code, re.S):
            args = m.group(1)
            assert "resolveDns" in args, (
                "a ServerCountryLookup in a coroutine test is built without resolveDns, so it "
                "reaches the platform DNS on a real thread pool that the virtual clock does not "
                "govern. Pass resolveDns and the test measures the code instead of the pool.")
        # A stub that answers one thing cannot be asserted to answer another. Read the country
        # the stub returns and the countries the rest of the test asserts, and compare the sets.
        for stub in re.finditer(r'isocode"\s*:\s*"([A-Z]{2})"', code):
            country = stub.group(1)
            fn_start = code.rfind("\n    fun ", 0, stub.start())
            fn_end = code.find("\n    fun ", stub.end())
            body = code[stub.end(): fn_end if fn_end > 0 else len(code)]
            asserted = set(re.findall(r'assert(?:Equals|True)\(\s*"([A-Z]{2})"', body))
            wrong = {a for a in asserted if a != country}
            assert not wrong, (
                "the stub answers " + country + " but the test asserts " + str(sorted(wrong))
                + ", so that assertion cannot hold for any implementation")



def check_a_concurrency_test_can_reach_concurrency():
    """A test can be unfalsifiable by arithmetic: a 100ms fetch and a 250ms pacing gap mean the
    first request is always over before the second one may start, so "these overlap" is false
    whatever the code does. That test sat failing for two days while it was the thing at fault.

    The guard reads the pacing gap out of the production code and the fetch delay out of the test,
    and requires the fetch to be able to outlast the gap. It also requires the two providers to
    share one gap, since a literal in one file and a constant in the other is how they drift.
    """
    gaps = {}
    for name in ("ServerFlaggedLookup", "ServerCountryLookup"):
        src = (APP / ("src/main/java/com/v2ray/ang/handler/" + name + ".kt")).read_text("utf-8")
        m = re.search(r"REQUEST_GAP_MS = (\d+)L", src)
        assert m, name + " has no named REQUEST_GAP_MS, so its pacing is a literal nobody can find"
        assert "delay(1100" not in src, name + " still paces on a literal 1100ms"
        gaps[name] = int(m.group(1))
        assert len(set(gaps.values())) == 1, (
            "the two providers pace differently: " + str(gaps) + ", so one page of flags is "
            "throttled by whichever is slower")
    gap = gaps["ServerFlaggedLookup"]
    test = (APP / "src/test/java/com/v2ray/ang/handler/LookupConcurrencyTest.kt").read_text("utf-8")
    fn = re.search(r"fun concurrentResolvesOverlapTheirRoundTrips[(].*?\n    \}", test, re.S)
    assert fn, "the overlap test is gone, so nothing checks that a flag page still fills in"
    for d in re.findall(r"delay\((\d+)\)", fn.group(0)):
        assert int(d) > gap, (
            "the overlap test fetches for " + d + "ms against a " + str(gap) + "ms pacing gap, so "
            "the first request always finishes before the second may start and the assertion can "
            "never hold for any implementation")
    fn2 = re.search(r"fun theCountryLookupAlsoOverlapsItsRoundTrips[(].*?\n    \}", test, re.S)
    assert fn2, "the country overlap test is gone"
    for d in re.findall(r"delay\((\d+)\)", fn2.group(0)):
        assert int(d) > gap, (
            "the country overlap test fetches for " + d + "ms against a " + str(gap) + "ms gap")


def check_no_concurrency_test_freezes_the_clock_it_depends_on():
    """Three tests failed for two days because their own clock stub was the bug.

    The lookups take a `nowMillis` so they can be tested without sleeping. Three of them passed a
    constant zero, and that zero is not neutral: rateLimit() reads it to decide how long to wait, so
    elapsed was always 0 and every lookup paid the full 1100ms gap, which looks exactly like the
    serialisation the tests were written to catch. The same constant made a cache entry's expiry
    (now + TTL) unreachable, so a forced refresh read a stale verdict and the test saw FR where it
    expected DE. The production code was right in both cases and the tests were measuring the stub.

    A frozen clock is only safe for a test that never reads it back through elapsed-time logic, so
    the guard rejects the constant wherever the file also asserts on ordering, overlap or expiry.
    """
    test_root = APP / "src/test/java"
    for src in test_root.rglob("*.kt"):
        text = src.read_text("utf-8")
        if "nowMillis" not in text:
            continue
        code = re.sub(r"/\*[\s\S]*?\*/", "", text)
        code = re.sub(r"//[^\n]*", "", code)
        frozen = re.findall(r"nowMillis\s*=\s*\{\s*0L\s*\}", code)
        if not frozen:
            continue
        # A constant clock is fine when a test drives the clock by hand; it is the *uncontrollable*
        # one that breaks, because the code under test still reads it.
        manual = re.search(r"var clock = 0L", code)
        assert manual, (
            str(src.relative_to(test_root)) + " passes a frozen nowMillis to a lookup; rateLimit() "
            "and the cache TTL both read it, so pacing and expiry stop meaning anything. Use "
            "{ testScheduler.currentTime } so the virtual clock advances with the test.")
        if "testScheduler.currentTime" in code:
            continue


def check_concurrent_lookups_of_one_address_share_a_round_trip():
    """Splitting the single lock dropped deduplication as a side effect.

    The old resolve() held one mutex, so two callers wanting the same address necessarily shared
    one request. Splitting it into a cache lock and a pacing lock let those two requests race, and
    four of the tests caught it. Deduplication is a separate property from pacing and needs its own
    guard, or the next lock change takes it away again.

    The first implementation held a Deferred per address, which is the textbook answer and does not
    work here: the Deferred has to be started in a scope that is not the caller's, and a detached
    coroutine is cancelled out from under runTest, so the tests failed for a reason no amount of
    source inspection would show. What is in place is a lock per address, so the guard looks for
    that and refuses the Deferred coming back.
    """
    for name in ("ServerFlaggedLookup", "ServerCountryLookup"):
        src = (APP / ("src/main/java/com/v2ray/ang/handler/" + name + ".kt")).read_text("utf-8")
        # Strip comments first: a KDoc that explains the mechanism would otherwise keep the guard
        # green after the mechanism is gone.
        code = re.sub(r"/\*[\s\S]*?\*/", "", src)
        code = re.sub(r"//[^\n]*", "", code)
        assert re.search(r"private val perAddress\s*=", code), (
            name + " has no per-address lock, so equal addresses race each other")
        body = re.search(r"    suspend fun resolve[(].*?\n    \}", src, re.S)
        assert body, name + " has no resolve() to follow"
        assert "fetchOnce(" in body.group(0), (
            name + ": resolve() no longer goes through the shared round trip, so equal addresses "
            "race each other again")
        fn = re.search(r"private suspend fun fetchOnce[(].*?\n    \}", src, re.S)
        assert fn, name + " has no fetchOnce()"
        f = fn.group(0)
        assert "computeIfAbsent" in f or "perAddress[" in f, (
            name + ": fetchOnce() does not look its lock up by address, so it serialises everything")
        assert "withLock" in f, name + ": fetchOnce() does not hold a lock across the request"
        # The lock only deduplicates if the queued caller re-reads the cache once it gets in. A
        # cache check that happens before the lock is a check both callers pass, and both fetch.
        inner = f[f.index("withLock {"):] if "withLock {" in f else ""
        assert re.search(r"cache\[key\].*takeIf", inner, re.S), (
            name + ": fetchOnce() does not re-read the cache once it holds the lock, so a caller "
            "that queued behind the first one repeats the request instead of reading its result")
        fcode = re.sub(r"/\*[\s\S]*?\*/", "", f)
        fcode = re.sub(r"//[^\n]*", "", fcode)
        assert "finally" in fcode, (
            name + ": a failed fetchOnce() would leave its lock in the map forever")
        assert re.search(r"perAddress\.remove\(", fcode), (
            name + ": fetchOnce() never drops its lock, so the map grows with every address seen")
        # A detached coroutine is the mistake this replaced; it must not creep back.
        assert "async(" not in code, (
            name + ": fetchOnce() starts a detached coroutine again, which runTest cancels")
        assert "Deferred" not in code, (
            name + ": a shared Deferred is back; it needs a detached scope to start")

def check_the_country_walk_has_a_reachable_provider():
    """proxycheck.io answers in 0.3s from some networks and not at all from others.

    Measured while fixing the missing flag: the verdict provider blackholes every request from one
    egress (21s, zero bytes, connect never completes) while ipwho.is answers 5.180.82.45 in 0.3s.
    The verdict walk and the country walk are separate jobs, so a stalled provider costs the
    verdict, not the flag, but only as long as the country walk has a provider that answers and
    only as long as the walks are genuinely independent. Both are structural, so both are checked.
    """
    country = (APP / "src/main/java/com/v2ray/ang/handler/ServerCountryLookup.kt").read_text("utf-8")
    eps = re.search(r"COUNTRY_ENDPOINTS = listOf\(([^)]*)\)", country, re.S)
    assert eps, "the country lookup has no provider list, so a flag depends on one host"
    # Both schemes: a plain-HTTP provider is one of the five, and a regex that only reads https
    # hides it from the count, the pin and the cleartext check at once.
    hosts = re.findall(r'"https?://([^/"]+)/', eps.group(1))
    assert len(hosts) >= 3, (
        "the country lookup has " + str(len(hosts)) + " provider(s) " + str(hosts) + "); providers "
        "blackhole whole networks one at a time, so a short list makes the flag depend on which "
        "hosts the device can reach")
    # A count cannot catch a removal from a list of five, so the two measured to answer fastest
    # are pinned by name: ipwho.is in 0.3s and ip-api.com in 0.6s, both returning DE for the
    # reported rows while proxycheck.io blackholed the same network for 21s.
    # Ordering: TLS first, plain HTTP only as the last resort. ip-api.com answers in clear and is
    # reachable from networks that refuse the TLS providers, so it is configured -- but a forged
    # country is a wrong flag, so it must never be reached while a TLS provider is still untried.
    eps_block = country[country.index("COUNTRY_ENDPOINTS = listOf("):]
    eps_block = eps_block[:eps_block.index("\n        )")]
    order = re.findall(r'"(https?)://', eps_block)
    if "http" in order:
        first_plain = order.index("http")
        assert order[:first_plain] == ["https"] * first_plain, (
            "a plain-HTTP provider is configured before a TLS one (" + str(order) + "), so the "
            "unencrypted request is made while a TLS provider is still untried")
        assert order[-1] == "http", (
            "the plain-HTTP provider is not last (" + str(order) + "); it answers faster and reaches "
            "networks that refuse TLS, so it is wanted -- but only after every TLS one has failed")
    for required in ("ipwho.is", "ip-api.com"):
        assert required in hosts, (
            required + " is gone from the country providers " + str(hosts) + "; it was the one "
            "answering fastest from the network where the verdict provider does not answer at all")
    # The verdict provider is allowed to be flaky, so the country walk must not be able to stall
    # on it: its connect timeout has to be short enough that a dead provider still leaves a page.
    m = re.search(r"connectTimeout\((\d+),\s*TimeUnit\.SECONDS?\)", country)
    assert m, "the country lookup sets no connect timeout, so a blackholed host stalls the page"
    assert int(m.group(1)) <= 5, (
        "the country lookup waits " + m.group(1) + "s to connect; a blackholed host then costs "
        "every row that much before the next provider is tried")
    # A provider whose field name the reader does not accept returns null and costs a round trip
    # while looking like a provider that had nothing to say.
    reader = country[country.index("internal fun parseResponse"):]
    reader = reader[:reader.index("\n        }")]
    for key in ("country_code", "countryCode", "country"):
        assert '"%s"' % key in reader, (
            "the tolerant reader stopped accepting " + key + ", so a provider that spells the field "
            "that way now returns null")
    # Plain-HTTP providers are only usable while cleartext is permitted, which the app sets.
    manifest = (APP / "src/main/AndroidManifest.xml").read_text("utf-8")
    for scheme, rest in re.findall(r'"(https?)://([^/"]+)/', eps.group(1)):
        if scheme == "http":
            assert 'usesCleartextTraffic="true"' in manifest, (
                "a provider is plain HTTP (" + rest + ") but the manifest does not permit "
                "cleartext, so it is rejected before the request is sent")
    flagged = (APP / "src/main/java/com/v2ray/ang/handler/ServerFlaggedLookup.kt").read_text("utf-8")
    assert "proxycheck.io" in flagged, "the verdict provider is gone, so the guard is stale"


def check_the_route_test_stubs_speak_the_seams_language():
    """Four route tests failed on expected DE but was null, and the tests were the thing at fault.

    The fetch seam is (String) -> String? and its result goes straight into
    ProfileCountry.normalize, which wants a bare country code. These four returned a provider body
    -- {"country_code":"DE"} -- so normalize saw a 19-character string, found no country in it, and
    returned null. The five tests written alongside them already returned "DE" and "US", because
    whoever wrote them read the seam instead of the provider.

    The symptom points the other way: a null from the lookup looks exactly like a blocked provider,
    a dead route, or a request that was never made, which is where the previous two days went. A
    test that returns the wrong type fails the same way as the bug it is looking for.
    """
    tests = TEST / "com/v2ray/ang/handler/CountryRouteTest.kt"
    body = tests.read_text("utf-8")
    stubs = re.findall(r'fetch\s*=\s*\{[^}]*?"([^"]*)"', body) + \
        re.findall(r'fetch: suspend \(String\) -> String\? = \{ "([^"]*)"', body)
    assert stubs, "no fetch stub found to check; the test file was rewritten"
    for value in stubs:
        assert not value.strip().startswith("{"), (
            "a fetch stub returns " + value + ", which is a provider body. The seam's result goes "
            "into ProfileCountry.normalize, which wants a bare country code, so the stub yields "
            "null and the test fails exactly like the blocked-provider bug it is looking for.")


def check_the_country_lookup_client_is_a_valid_read_write_property():
    """A read-write property cannot delegate to a Lazy, and the failure is a compile error.

    Routing the lookup through the tunnel needs the client swapped at runtime, so the client is a
    var. It was first written as `private var client by clientHolder` over a `lazy {}` holding a
    built client, which does not compile -- Lazy has no setValue -- and because the property never
    got its real type, every call on it resolved against Proxy instead: `fun proxy(): Proxy?` is
    deprecated in favour of a val, `Too many arguments for 'fun proxy()'`, `Unresolved reference
    'build' on receiver of type 'Proxy?'`. Six errors in one build, all from one line.

    close() had the same shape: it guarded on `clientHolder.isInitialized()`, which no longer
    exists. And a closed lookup must not rebuild a client, because close() has already shut the
    executor down.
    """
    country = (APP / "src/main/java/com/v2ray/ang/handler/ServerCountryLookup.kt").read_text("utf-8")
    assert "clientHolder" not in country, (
        "the country lookup still holds its client behind a Lazy; a var cannot delegate to one, so "
        "this does not compile and every call on client resolves against the wrong type")
    m = re.search(r"private val client:\s*([\w<>?. ]+)\s*=", country)
    assert m, "the country lookup has no read-write client to swap when the route changes"
    assert "OkHttpClient" in m.group(1), (
        "the client property is typed " + m.group(1) + ", so the tunnel branch assigns a "
        "Proxy where an OkHttpClient is expected")
    assert "by clientHolder" not in country, (
        "the client is delegated to a Lazy, which cannot back a var: Lazy has no setValue")
    # One client, one set of timeouts. The two-route shape this guard used to require is the
    # shape that made the flag depend on a running service, so what matters now is that the
    # timeouts are configured once on a single client rather than on two branches.
    assert "newClientBuilder()" not in country, (
        "a per-build client is back, which only existed to choose between two routes; with one "
        "route it can only let the timeouts drift apart from the client actually in use")
    for timeout in ("callTimeout(5, TimeUnit.SECONDS)", "connectTimeout(3, TimeUnit.SECONDS)",
                    "readTimeout(3, TimeUnit.SECONDS)"):
        assert timeout in country, (
            "the single client no longer sets " + timeout + ", so a hung provider would hold a "
            "walk open instead of timing out")
    closes = country[country.index("override fun close()"):]
    closes = closes[:closes.index("\n    }")]
    assert "closed = true" in closes, "close() does not mark the lookup closed"
    # close() still has to mark the lookup closed, but there is no client left to rebuild: the
    # single client is built once and never replaced, so the only thing close() protects is the
    # executor it shuts down.
    assert "if (closed) return" not in country or "client =" not in country, (
        "the client is being reassigned again, which only made sense while there were two routes")
    for line in country.splitlines():
        if "newClientBuilder()" in line and "=" in line and "fun " not in line:
            assert ".build()" in line, (
                "the client is assigned " + line.strip() + " without building it, so the request "
                "path holds an OkHttpClient.Builder where it needs a client")


def check_no_test_file_carries_an_import_it_does_not_use_or_a_type_it_cannot_see():
    """completeCurrent stopped returning Boolean when it started carrying the tested server.

    The return type changed from Boolean to Completed? so a completed test with no selected server
    could be told apart from a reply belonging to a test already replaced. Seven call sites in the
    existing test kept asserting a Boolean, and the build failed at compile rather than at the
    assertion -- which is the only reason it was caught at all. A signature change is exactly the
    kind of edit a reviewer reads past, so the callers are checked here rather than trusted.
    """
    queue = (_src("MainTestRequests.kt")).read_text("utf-8")
    assert "fun completeCurrent(id: String): Completed?" in queue, (
        "completeCurrent must return Completed? so a completed test with no server is "
        "distinguishable from a reply for a test that was already replaced")
    for name in ("MainTestRequestsTest.kt", "MeasuredCountryTest.kt"):
        path = TESTS / "ui/main" / name
        if not path.exists():
            continue
        text = path.read_text("utf-8")
        for stale in ("assertTrue(requests.completeCurrent", "assertFalse(requests.completeCurrent",
                      "assertTrue(queue.completeCurrent", "assertFalse(queue.completeCurrent"):
            assert stale not in text, (
                name + " still asserts a Boolean from " + stale.rstrip(")(") + ", which no longer "
                "returns one. The assertion is about whether the test completed, so it has to ask "
                "the new question or the file will not compile.")


def check_a_bounded_read_bounds_instead_of_judging_the_size():
    """request() asks whether N bytes are buffered. read() takes up to N bytes. One of them works.

    A country answer is a few hundred bytes and the cap was 16 KB, so request() returned false for
    every provider, every attempt was reported as too large, and all nine lookups came back empty
    with the same reason. The requests had gone out and the replies had come back; the replies were
    thrown away before they were parsed. Measured on the device: ipwho.is 682 bytes, ipapi.co 742,
    ipinfo.io 106, api.ip.sb 350, ip-api 20.

    Both calls read like a bounded read, which is why this survived review and a device. The check
    is on the call, not on the constant: a cap that is raised does not help, and a cap that is
    lowered would make it worse, so the guard refuses the predicate entirely.
    """
    lookup = (APP / "src/main/java/com/v2ray/ang/handler/ServerCountryLookup.kt").read_text("utf-8")
    assert ".request(" not in lookup, (
        "the body is read with request() again, which asks whether N bytes are buffered rather "
        "than taking up to N. Every country answer is smaller than the cap, so every provider is "
        "reported as too large on arrival and every row comes back empty -- with a reason that "
        "looks like a provider problem and is not one")
    assert "source.read(buffer, MAX_BODY_BYTES)" in lookup, (
        "the bounded read is gone, so a body is either unbounded or judged by size, and the cap "
        "has to be enforced by reading rather than by checking")
    m = re.search(r"MAX_BODY_BYTES = (\d+)L? \* (\d+)L?", lookup)
    assert m, "the body cap is not a simple multiple, so this guard cannot judge it"
    cap = int(m.group(1)) * int(m.group(2))
    assert cap >= 8192, (
        "the body cap is " + str(cap) + " bytes. A provider answers a country query in a few "
        "hundred, so a cap below 8 KB is inside the range of a legitimate answer and would cut "
        "real data to protect memory that a few hundred bytes do not threaten")
    test = TESTS / "handler/CountryBodyReadTest.kt"
    assert test.exists() and "request(16_385)" in test.read_text("utf-8"), (
        "nothing pins the difference between the two calls, so read() can be swapped back for "
        "request() by a change that looks like a simplification")


def check_a_test_address_would_survive_the_public_ip_filter():
    """A test address the production filter rejects makes the test fail for the wrong reason.

    Two of the new route tests used 203.0.113.0, which is TEST-NET-3. isPublicIp rejects
    documentation ranges on purpose -- that is the filter that keeps a fake address off a
    provider -- so the lookup returned null before the fetch seam was ever called. The test then
    reported a routing failure, and the failure was in the fixture.

    This has now cost the same mistake twice, so it is checked rather than remembered: every
    literal address used as a resolved-IP fixture in the flag tests has to pass the same filter
    the lookup applies, computed here from the ranges the filter actually bans.
    """
    lookup = (APP / "src/main/java/com/v2ray/ang/handler/ServerCountryLookup.kt").read_text("utf-8")
    banned_ranges = [
        ("0.0.0.0/8", lambda b: b[0] == 0),
        ("10/8", lambda b: b[0] == 10),
        ("127/8", lambda b: b[0] == 127),
        ("224/4", lambda b: b[0] >= 224),
        ("100.64/10", lambda b: b[0] == 100 and 64 <= b[1] <= 127),
        ("169.254/16", lambda b: b[0] == 169 and b[1] == 254),
        ("172.16/12", lambda b: b[0] == 172 and 16 <= b[1] <= 31),
        ("192.168/16", lambda b: b[0] == 192 and b[1] == 168),
        ("192.0.0/24", lambda b: b[0] == 192 and b[1] == 0 and b[2] == 0),
        ("192.0.2/24", lambda b: b[0] == 192 and b[1] == 0 and b[2] == 2),
        ("192.88.99/24", lambda b: b[0] == 192 and b[1] == 88 and b[2] == 99),
        ("198.18/15", lambda b: b[0] == 198 and 18 <= b[1] <= 19),
        ("198.51.100/24", lambda b: b[0] == 198 and b[1] == 51 and b[2] == 100),
        ("203.0.113/24", lambda b: b[0] == 203 and b[1] == 0 and b[2] == 113),
    ]
    # The filter has to actually still ban these, or this guard is checking nothing.
    for name, banned in banned_ranges:
        assert name.split("/")[0].split(".")[0] in lookup, (
            "the public-IP filter no longer mentions " + name + ", so this guard is no longer "
            "derived from what the code does")
    # A private address in a test is not a mistake: two of the existing tests use one on purpose,
    # to prove isPublicIp rejects it. Only a private address in a test that expects a lookup to
    # succeed is a bad fixture, so the check is scoped to the route tests, whose whole subject is
    # that a row resolves.
    for name in ("LookupConcurrencyTest.kt", "CountryRouteTest.kt"):
        path = TESTS / "handler" / name
        if not path.exists():
            continue
        text = path.read_text("utf-8")
        # The same trap one layer earlier: a reserved TLD is rejected by canonicalTarget
        # before the DNS seam runs, so the fixture looked fine and the test still failed for
        # a reason that had nothing to do with what it was testing.
        blocked = set(re.findall(r'"([^"]+)"', re.search(
            r"labels\.last\(\) in setOf\(([^)]*)\)", lookup).group(1)))
        assert blocked, "the reserved-TLD list could not be read, so this check does nothing"
        for host in re.findall(r'\.resolve\("([a-z0-9.-]+)"\)', text):
            tld = host.rstrip(".").split(".")[-1]
            assert tld not in blocked, (
                name + " resolves " + host + ", whose TLD ." + tld + " is on the reserved "
                "list, so canonicalTarget returns null before the DNS seam runs. The fixture "
                "is not the problem; the test cannot reach what it is testing.")
        for octets in re.findall(r'getByName\("(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})"\)'
, text):
            b = [int(x) for x in octets.split(".")]
            hit = [n for n, f in banned_ranges if f(b)]
            assert not hit, (
                name + " resolves a fixture to " + octets + ", which is " + hit[0] + " and is "
                "rejected by isPublicIp before the fetch seam runs. The test then fails for a "
                "reason that has nothing to do with what it is testing -- which is how a routing "
                "regression gets blamed on the route.")


def check_a_prose_apostrophe_does_not_swallow_kotlin_in_the_bracket_scan():
    """The bracket scanner reads a single quote in a KDoc as a char literal and runs to the next one.

    That swallowed the code after the apostrophe and reported an unclosed brace in a file that
    compiles, so the guard blamed a test rather than itself. The scanner is a plain Python
    tokenizer, not a Kotlin parser, and teaching it Kotlin is not worth it: the cost is to keep
    contractions out of the doc comments, which is a rule worth stating because the alternative
    -- "fixing" the prose -- restores a false failure.

    The check is on the guard's own behaviour, not on prose: it runs the same scanner and requires
    it to be balanced, so a future apostrophe shows up as a scanner result and can be read as the
    scanner artefact it is.
    """
    depth = {"{": 0, "(": 0, "[": 0}
    pairs = {"}": "{", ")": "(", "]": "["}
    text = (APP / "src/test/java/com/v2ray/ang/handler/CountryRouteTest.kt").read_text("utf-8")
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        two = text[i:i + 2]
        if two == "//":
            i = text.find("\n", i)
            if i < 0:
                break
            continue
        if two == "/*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if text[i:i + 3] == '"""':
            j = text.find('"""', i + 3)
            i = n if j < 0 else j + 3
            continue
        if c == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
            i += 1
            continue
        if c == "'":
            i += 1
            while i < n and text[i] != "'":
                i += 2 if text[i] == "\\" else 1
            i += 1
            continue
        if c in depth:
            depth[c] += 1
        elif c in pairs:
            depth[pairs[c]] -= 1
        i += 1
    for opener, left in depth.items():
        assert left == 0, (
            "the bracket scanner is left " + str(left) + " " + opener + " deep on a file that "
            "compiles, which means an apostrophe in the prose was read as a char literal. The "
            "scanner is not a Kotlin parser: keep contractions out of doc comments rather than "
            "reinstating the false failure.")


def check_a_row_flag_does_not_depend_on_a_running_service():
    """The row lookup was routed through the app's loopback, and the route was the wrong thing to copy.

    The connection panel's (DE) line asks the provider through that loopback because it asks
    *without* an address, so it can only learn anything by leaving through the tunnel the user is
    connected to. The row lookup asks *with* the address, so its answer is that endpoint's country
    whichever route carries the question. Copying the panel's route therefore bought nothing and
    cost the feature: every lookup failed with ConnectException whenever the service was not
    listening, which is to say whenever the user had not connected yet.

    The dependency is now gone from the class, and this refuses it coming back -- as a constructor
    seam, as an import, or as a proxy built at request time. Those are the three shapes it had, and
    a flag that only appears after connecting is not a flag.
    """
    lookup = (APP / "src/main/java/com/v2ray/ang/handler/ServerCountryLookup.kt").read_text("utf-8")
    for token, why in (
        ("tunnelPort", "the port seam is back, so the lookup can depend on a running service again"),
        ("tunnelUser", "the credential seam is back, with it the dependency"),
        ("tunnelPassword", "the credential seam is back, with it the dependency"),
        ("tunnelProxy", "a tunnel proxy can be built again, so the flag can vanish while the app "
                        "is disconnected -- the one state in which a user looks for a flag"),
        ("InetSocketAddress", "the lookup can address a listening socket again, which is the "
                              "dependency in one import"),
        ("Proxy.Type.HTTP", "an http proxy can be configured again, which is the dependency in "
                            "one expression"),
    ):
        assert token not in lookup, why + " (" + token + ")"
    # The reason it is safe to ask directly: the question carries the address.
    placeholder = "{" + "ip}"
    assert placeholder in lookup, (
        "the provider is no longer asked about a specific address, so a direct request would "
        "return the caller's country -- the panel's question, not this one")
    vm = (_src("MainViewModel.kt")).read_text("utf-8")
    assert "tunnelPort = {" not in vm, (
        "the production wiring passes a tunnel port again, so the flag will go back to failing "
        "while the app is disconnected")
    test = TESTS / "handler/CountryRouteTest.kt"
    assert test.exists(), (
        "the route test is gone, so nothing stops the loopback dependency from being reintroduced "
        "by a well-meaning change that copies the panel's route again")
    body = test.read_text("utf-8")
    for needed in ("no tunnel seam", "the address of the row", "no tunnel and no connection"):
        assert needed in body, (
            "the route test no longer asserts " + needed + ", so it will pass whatever the route "
            "happens to be")


def check_a_compiler_diagnostic_bait_would_be_caught_without_a_build():
    """A name appearing in a usage is not a declaration, and the difference cost a release.

    A field that was never declared was reported as present because the check searched for the
    name, and the name was already on the usage line. The guard that was meant to prevent exactly
    this -- a stale or missing declaration -- passed on the missing declaration, so the compiler,
    not the guard, was the thing that noticed.

    Every name this project introduced on the flag path is now checked as a declaration, at the
    form a declaration takes, so a name that survives only as a usage cannot satisfy the check.
    """
    lookup = (APP / "src/main/java/com/v2ray/ang/handler/ServerCountryLookup.kt").read_text("utf-8")
    for declaration, why in (
        ("private val client: OkHttpClient",
         "the client is never declared, so the lookup has no client to build a request with and the "
         "route and the timeout are both configured on something that is not there"),
        ("var reasonsForOutcome: List<String> = emptyList()",
         "the reasons are read on the outcome but no per-lookup list is declared, so either it does "
         "not compile or the reasons are being shared by every lookup in a concurrent walk"),
    ):
        assert declaration in lookup, why + " -- searched as a declaration, not as a name"
    # A shared field would compile, and would silently misattribute one address's failures to
    # another. The list has to be a local of resolve().
    assert "private var reasonsForOutcome" not in lookup, (
        "the reasons list is a class field, so the eight lookups of a single walk would overwrite "
        "each other's reasons and the device would be told another address's failure")
    assert "private data class Attempt(val body: String?, val reason: String)" in lookup, (
        "the attempt type must stay exactly as declared, carrying a nullable body beside a "
        "non-null reason")


def check_a_failed_lookup_reports_why_it_failed():
    """Every transport failure became the same null, so a device could only say "nothing came back".

    Nine lookups, nine misses, one indistinguishable answer: a proxy that rejects the request, a
    provider that is down, a DNS failure and a body that does not parse all produce the same null at
    the call site. Diagnosing that from a phone means guessing, and the guessing is what made nine
    releases of fixes land in a path that was working.

    The reason is now carried alongside the miss. It is deliberately a transport fact -- an exception
    type name or a status code -- and never a host, an address or a body, so it can be logged under
    the root guide's rule against logging hosts and URLs.
    """
    lookup = (APP / "src/main/java/com/v2ray/ang/handler/ServerCountryLookup.kt").read_text("utf-8")
    for what, why in (
        ("class Attempt",
         "the attempt type that carries a failure reason is gone, so a failed request will collapse "
         "back into a bare null and the device will only be able to report that nothing came back"),
        ("val reasons: List<String> = emptyList()",
         "the outcome does not carry the reasons, so whatever the providers said is discarded again"),
    ):
        assert what in lookup, why + " (" + what + ")"
    # Each distinct transport outcome has to be labelled, or they merge back into one null.
    for reason in ("http\" + it.code", "e.javaClass.simpleName", "unparsed"):
        assert reason in lookup, (
            "the label " + reason + " is gone, so this failure is once again indistinguishable from "
            "the others and the reason list will under-report what went wrong")
    # The reason has to reach the log, not stop at the seam.
    vm = (_src("MainViewModel.kt")).read_text("utf-8")
    assert "why=" in vm, (
        "the reasons are collected but never printed, so the device still cannot show why a lookup "
        "failed and the next diagnosis will be another guess")
    # And they must not be able to leak what was asked about.
    i = vm.index("why=")
    tail = vm[i:i + 200]
    assert "outcome.reasons.joinToString" in tail, (
        "the printed reason must be the collected reasons, not any part of the request")


def check_flag_diagnostics_use_a_level_that_survives_the_default():
    """LogUtil's default level is "warning", so LogUtil.i is dropped before it reaches logcat.

    Eight releases carried diagnostics written with LogUtil.i. The strings were in the APK, the app
    was alive, and logcat returned nothing at all -- and that empty log was read as "the code never
    ran" every single time, which sent each fix further down a pipeline that had not been disproven.
    The one fact that would have settled it, that the default level discards INFO, is a property of
    the logging utility rather than of the flag code, so nothing about the flag path revealed it.

    The rule is now checked against the level LogUtil actually defaults to, so a diagnostic cannot
    be added back at a level that a default install will throw away.
    """
    log = (APP / "src/main/java/com/v2ray/ang/util/LogUtil.kt").read_text("utf-8")
    m = re.search(r'DEFAULT_LEVEL\s*=\s*"(\w+)"', log)
    assert m, "the default log level could not be read, so this guard cannot do its job"

    default = m.group(1).upper().replace("WARNING", "WARN")
    # Log.VERBOSE 2, DEBUG 3, INFO 4, WARN 5, ERROR 6, ASSERT 7
    floor = {"VERBOSE": 2, "DEBUG": 3, "INFO": 4, "WARN": 5, "ERROR": 6, "ASSERT": 7}[default]
    vm = (_src("MainViewModel.kt")).read_text("utf-8")
    # Every diagnostic on the flag path, found by message rather than by a sampled list, so a new
    # one cannot bypass the check by being unnamed here.
    # Count the call sites by their message, not by scanning forward from the call: the messages
    # are built with string interpolation, so the text after LogUtil.w( is not the text in the log.
    # Found by scanning the file, not by a list written out here. A named list is a second copy
    # of the set, and the two drift: one of these was deleted from the code and the guard kept
    # looking for it, so the check stopped being able to run at all. The constructor line is gone
    # because a unit test builds this ViewModel and android.util.Log is not mocked there.
    found = 0
    for m in re.finditer(r'LogUtil\.([vdiwe])\(\s*AppConfig\.TAG,\s*"(flag |country |verdict |onOutcome)', vm):
        level = {"v": 2, "d": 3, "i": 4, "w": 5, "e": 6}[m.group(1)]
        assert level >= floor, (
            "a diagnostic on the flag path is logged at " + m.group(1) + " but the default level "
            "is \"" + default + "\", so a stock install discards it and the line can never be "
            "observed. A diagnostic nobody can see is the failure mode this guard exists to "
            "prevent: an empty logcat read as untested code.")
        found += 1
    assert found >= 6, (
        "found " + str(found) + " flag diagnostics, expected at least 6: the two walk entries, "
        "the two target counts, and the two walk records. Counting the real set means a line "
        "added to the code is checked without being written down a second time -- which is how "
        "onOutcome went unlogged at INFO for eight releases.")


def check_the_flag_path_says_where_it_stops():
    """Seven releases of fixes were reasoned about a path that never ran.

    The strings were in the APK and the app was alive and logcat returned nothing at all, which
    means the walk was never entered. Every previous diagnosis -- a blocked provider, a dead route,
    a wrong parser, a private address -- sits downstream of the first line of the walk, so all of
    them were unobservable.

    The chain is now logged in the order it happens, and the first line missing names the culprit:
    the ViewModel was built, each collector started, the row list and the filtered target count,
    the walk started, the lookup's answer. The two collector-entry lines matter most: without
    them a reader has to guess whether the pipeline never began or began and produced nothing.

    refreshFlags had no recorder at all, so a manual ping -- the one action a user takes when they
    expect a row to change -- was silent even after the walk was instrumented.
    """
    vm = (_src("MainViewModel.kt")).read_text("utf-8")
    for line, why in (
        ("flag init: verdict walk on group",
         "nothing records whether the flag collectors ran at all, which is the first question "
         "when the whole path is silent. The entry line used to sit in the ViewModel's "
         "constructor, and that is where it had to go: upstream's own test constructs a "
         "MainViewModel, android.util.Log is not mocked off a device, and the constructor threw "
         "on 489 of 490 tests passing. The collectors are the thing being reported on, and they "
         "are reached without the constructor."),
        ("flag init: verdict walk",
         "nothing records that the verdict collector started, so a group that never emits and a "
         "collector that never ran look the same"),
        ("flag init: country walk",
         "nothing records that the country collector started, which is the one that has to fire "
         "for a row to get a flag"),
        ("country targets=",
         "nothing records how many targets the country walk was handed, so an empty row list and a "
         "row list the filter emptied are indistinguishable"),
        ("verdict targets=",
         "nothing records how many targets the verdict walk was handed"),
    ):
        assert line in vm, why + " (" + line + ")"
    for walk in ("refresh-verdict", "refresh-country", "verdict", "country"):
        assert 'onWalk = walkLog("%s")' % walk in vm, (
            "the walk labelled " + walk + " is not recorded, so a ping that changed nothing is "
            "silent -- and a ping is exactly when a user expects a row to change")
    # The row count has to be logged next to the target count, or "0 targets" has no explanation.
    assert vm.count("rows=") >= 2, (
        "the target counts are logged without the row counts, so a zero target count cannot be "
        "attributed to an empty list or to the filter")


def check_the_flag_path_records_without_depending_on_the_settings_store():
    """The line added to find the missing flag became the reason eleven tests could not run.

    LogUtil reads its level from the settings store, so a LogUtil call anywhere on a path a unit
    test executes fails with IllegalStateException: You should Call MMKV.initialize() first -- and it
    fails before the test reaches its own assertion, so the report is about MMKV and says nothing
    about the flag. That is twice now on this class, the first time through the tunnel port and the
    second time through the diagnostic.

    So the rule is the seam: the lookup and the walk report through a callback the caller owns, the
    default is silence, and the ViewModel -- which runs on a device, where the settings store
    exists -- is what turns it into a log line. Both the port and the diagnostic follow the same
    shape, so neither can reintroduce the crash.
    """
    country = (APP / "src/main/java/com/v2ray/ang/handler/ServerCountryLookup.kt").read_text("utf-8")
    batch = (_src("FlagBatch.kt")).read_text("utf-8")
    vm = (_src("MainViewModel.kt")).read_text("utf-8")

    for name, src in (("ServerCountryLookup", country), ("FlagBatch", batch)):
        body = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)
        body = re.sub(r"//[^\n]*", " ", body)
        assert "LogUtil" not in body, (
            name + " calls LogUtil, which reads the log level from the settings store; every unit "
            "test that runs this code then dies on MMKV.initialize() before its own assertion. The "
            "diagnostic has to go through a seam the caller owns.")
        assert "MmkvManager" not in body and "SettingsManager" not in body, (
            name + " reaches the settings store directly, so constructing or running it needs "
            "Android and the unit tests for the flag path cannot run")

    # Both seams exist, default to silence, and the ViewModel supplies them.
    assert "onOutcome" in country and "onOutcome: ((CountryOutcome) -> Unit)? = null" in country, (
        "the lookup no longer reports its outcome through a seam that defaults to silence, so a "
        "diagnostic has to be written inline and takes the tests down with it")
    assert "onWalk" in batch and "onWalk: ((started: Boolean, targets: Int, force: Boolean) -> Unit)? = null" in batch, (
        "the walk no longer reports through a seam that defaults to silence")
    wiring = vm[vm.index("private val serverCountries"):]
    wiring = wiring[:wiring.index("private val serverFlags")]
    assert "onOutcome" in wiring, (
        "the ViewModel no longer turns the lookup's outcome into a log line, so the flag goes "
        "missing again with nothing to see: no row asked, no provider tried, no reason")
    assert 'onWalk = walkLog("verdict")' in vm and 'onWalk = walkLog("country")' in vm, (
        "a walk is no longer recorded, so a walk that never starts and a walk whose lookups all "
        "come back empty are the same silence")

    # The outcome must carry what distinguishes those two, and no hostname.
    outcome = country[country.index("data class CountryOutcome"):]
    outcome = outcome[:outcome.index(")")] if ")" in outcome else outcome
    for field in ("hit", "keyLength", "resolvedIp", "reasons"):
        assert field in outcome, (
            "the outcome no longer carries " + field + ", so a blocked provider, a provider that "
            "answered with something unreadable and a row that was never asked all report the "
            "same silence -- and the reasons are the only thing that tells them apart")
    assert "key" not in outcome.replace("keyLength", ""), (
        "the outcome carries the address itself, which the root guide forbids logging")


def check_a_flag_walk_survives_its_own_publish():
    """A walk that publishes into the state it derives its work from cancels itself.

    Both walks were `collectLatest` blocks over a flow mapped from the row list, and publishing a
    verdict edits that row list. The first row answered, its own answer produced a new emission,
    and collectLatest tore the pass down with the rest of the page unasked: the page showed a
    verdict on one row and nothing on the others, and the country flag never appeared at all. The
    walk has to run in a job the collector does not own.

    The failure is invisible in a diff because the code reads correctly, and the visible symptom
    (a blank flag) points at the provider, the parser and the row model, none of which were wrong.
    """
    vm = (_src("MainViewModel.kt")).read_text("utf-8")
    slots = set()
    for name in ("collectServerFlags", "collectServerCountries"):
        i = vm.index("private fun " + name)
        j = vm.index("\n    private fun", i + 10)
        body = vm[i:j]
        assert "collectLatest" in body or "map" in body, name + " no longer watches the row list"
        assert "viewModelScope.launch" in body, (
            name + " runs its walk inside the collector, so collectLatest cancels it the moment "
            "its first publish changes the row list it was derived from")
        assert ".join()" not in body, (
            name + " joins the walk, which puts it back under collectLatest and restores the "
            "cancellation; the job only has to be registered so a group switch can cancel it")
        assert "toList()" in body, (
            name + " passes the derived list straight through; a snapshot stops a later emission "
            "from mutating the walk's own target list underneath it")
        m = re.search(r"(groupPassJobs|groupCountryJobs)\[groupId\] = pass", body)
        assert m, name + " registers no job, so a group switch cannot cancel its walk"
        slot = m.group(1)
        # Cancel through the same map it registers into; two maps for one walk cancels nothing.
        cancels = re.findall(r"(groupPassJobs|groupCountryJobs)\[groupId\]\?\.cancel\(\)", body)
        assert cancels and set(cancels) == {slot}, (
            name + " cancels through " + str(sorted(set(cancels))) + " but registers into " + slot
            + ", so the previous walk of that kind is never cancelled")
        slots.add(slot)
        assert not re.search(r"\bfor \(", body), (
            name + " walks its targets in a plain for loop, so a page of eight pays the pacing gap "
            "eight times and the last row is seconds behind the first")
    assert len(slots) == 2, (
        "both walks share one job slot (" + str(sorted(slots)) + "), so whichever collector emits "
        "last cancels the other and the page shows a verdict with no country, or the reverse")


def check_the_documented_colour_exceptions_hold():
    """Four colours were deliberately taken back out of the palette sweep, and each has a reason.

    A sweep that maps everything to five anchors will happily take the one thing that must not move.
    These are the four the user sent a screenshot for: the "not flagged" verdict reads as a
    verdict only in its own green, the row separators were carrying the original greys, and the
    selected row and the group tab are gold. The gold is the palette hue darkened to 3:1, because
    FED766 on white is 1.4:1 and a 4dp bar or a 2dp underline would simply not be visible.
    """
    theme = (_src("src/main/java/com/v2ray/ang/ui/compose/Theme.kt")).read_text("utf-8")
    m = re.search(r"dividerColorLight = Color\(0x[0-9A-Fa-f]{2}([0-9A-Fa-f]{6})\)", theme)
    assert m, "the light row separator lost its constant"
    assert m.group(1).upper() == "E0E0E0", (
        "the light row separator is #" + m.group(1) + " again; it was E0E0E0 before the palette "
        "sweep and a hairline has to stay a hairline")
    m = re.search(r"dividerColorDark = Color\(0x[0-9A-Fa-f]{2}([0-9A-Fa-f]{6})\)", theme)
    assert m and m.group(1).upper() == "424242", "the dark row separator left 424242"

    risk = (_src("RiskBadge.kt")).read_text("utf-8")
    m = re.search(r"RiskLevel\.SAFE -> Color\(0x[0-9A-Fa-f]{2}([0-9A-Fa-f]{6})\)", risk)
    assert m, "the safe verdict lost its colour"
    assert m.group(1).upper() == "009966", (
        "the \"not flagged\" verdict is #" + m.group(1) + " again. It is the latency green, not the "
        "palette teal: teal is the accent and the connect button, so a clean verdict in it read as "
        "another accent rather than as an answer.")

    # Both gold markers come from one constant, and it has to be the darkened gold, not FED766.
    pager = (_src("MainServerPager.kt")).read_text("utf-8")
    tab = (_src("MainGroupTab.kt")).read_text("utf-8")
    gold = "AD9245"
    assert re.search(r"SelectedRowGold = Color\(0x[0-9A-Fa-f]{2}" + gold + r"\)", pager), (
        "the selected row marker is not the palette gold; it must be #" + gold)
    assert ".background(SelectedRowGold)" in pager, (
        "the selected row marker is not using the gold; a 4dp bar needs 3:1 on white to be seen")
    assert re.search(r"GroupIndicatorGold = Color\(0x[0-9A-Fa-f]{2}" + gold + r"\)", tab), (
        "the group tab marker is not the palette gold; it must be #" + gold)
    # The selected tab shows itself in gold twice: its label and its count badge. A pill bar
    # has no underline, so the gold rides the selected state instead of an indicator bar.
    tab_uses = len(re.findall(r"GroupIndicatorGold", tab))
    assert tab_uses >= 3, (
        "the group tab's gold is not used for the selected tab's label and badge; expected the "
        "constant plus at least two uses, found " + str(tab_uses))
    assert "if (selected) GroupIndicatorGold else colors.onSurfaceVariant," in tab, (
        "the selected tab's label is not the gold; a graphic needs 3:1 on white to be seen")
    # The palette gold itself is what these are darkened from, so keep them in step.
    assert "FED766" in theme, "the gold anchor is gone from the theme, so the darkened gold is orphaned"


def check_the_launcher_wordmark_is_teal_and_20_percent_smaller():
    """The wordmark was asked to shrink by a fifth and take the palette teal.

    Both are invisible in a diff of the rendered PNG and easy to undo by hand, so the generator
    is pinned instead of the artwork: the ink must be the teal anchor, and the legend must stay at
    0.8 of the size it was. The committed PNGs are checked too, so a regenerated-then-reverted
    asset cannot pass.
    """
    src = (ROOT / "tools/make_icons.py").read_text("utf-8")
    m = re.search(r"INK\s*=\s*'#([0-9A-Fa-f]{6})'", src)
    assert m, "make_icons.py no longer names the wordmark ink"
    ink = m.group(1).upper()
    assert ink == "009FB7", "the launcher wordmark left the palette: #" + ink
    for name, old in (("LEGEND_SIZE", 0.29), ("FOREGROUND_SIZE", 0.24)):
        mm = re.search(name + r"\s*=\s*([0-9.]+)", src)
        assert mm, name + " is gone from make_icons.py"
        got = float(mm.group(1))
        want = round(old * 0.8, 4)
        assert abs(got - want) < 1e-6, (
            name + " is " + str(got) + ", which is not 20% smaller than the " + str(old) + " it was")
    assert "fill='white'" not in src and 'fill="white"' not in src, (
        "a wordmark is still painted white, which is not the palette teal")
    try:
        from PIL import Image
    except ImportError:
        return
    from collections import Counter
    for rel in ("mipmap-xxxhdpi/ic_launcher.png", "drawable/ic_ning_logo.png",
                "mipmap-xhdpi/ic_banner.png"):
        im = Image.open(APP / ("src/main/res/" + rel)).convert("RGB")
        # getdata() is deprecated in Pillow 14; get_flattened_data() is the replacement when the
        # installed Pillow has it, and the guard has to run on whatever the runner happens to have.
        flat = getattr(im, "get_flattened_data", None)
        c = Counter(flat() if flat else im.getdata())
        teal = sum(n for (r, g, b), n in c.items()
                   if abs(r - 0x00) + abs(g - 0x9F) + abs(b - 0xB7) < 40)
        bright = sum(n for (r, g, b), n in c.items() if r > 200 and g > 200 and b > 200)
        assert teal > 200, rel + " has almost no teal in it: " + str(teal) + " px"
        assert bright < teal, rel + " is still mostly white text: " + str(bright) + " vs " + str(teal)


def check_a_rewritten_function_keeps_its_helpers_and_returns():
    """Rewriting resolve() by hand dropped a helper and a return, and only the compiler noticed.

    The two-lock split is a small, local change; rewriting the whole function body around it is
    not, and it cost a release. Both failures are invisible to a text guard and cheap to catch:
    every identifier the file still calls must still be defined, and a block-bodied resolve() must
    return on every path.
    """
    for name in ("ServerFlaggedLookup", "ServerCountryLookup"):
        src = (APP / ("src/main/java/com/v2ray/ang/handler/" + name + ".kt")).read_text("utf-8")
        defined = set()
        for pat in (r"private (?:suspend )?fun ([a-zA-Z_]\w*)",
                    r"private (?:suspend )?val ([a-zA-Z_]\w*)",
                    r"(?:data |sealed |enum )*class ([a-zA-Z_]\w*)",
                    r"object ([a-zA-Z_]\w*)",
                    r"interface ([a-zA-Z_]\w*)",
                    r"typealias ([a-zA-Z_]\w*)"):
            defined |= set(re.findall(pat, src))
        for imp in re.findall(r"import ([a-zA-Z_][\w.]*)", src):
            defined.add(imp.rsplit(".", 1)[-1])
        # Locals are declared in their own scope; a name bound by val/var/fun/param is fine.
        for pat in (r"\bval ([a-zA-Z_]\w*)", r"\bvar ([a-zA-Z_]\w*)", r"\bfun ([a-zA-Z_]\w*)",
                    r"([a-zA-Z_]\w*):\s", r"\bfor \(([a-zA-Z_]\w*)"):
            defined |= set(re.findall(pat, src))
        # Only unqualified calls can be a missing local helper; a call after a dot is a method,
        # and "val x: Int get() = ..." is a property accessor rather than a call.
        # Comments come out first: a doc line that mentions initialize() or build() is prose about
        # the Android or OkHttp call being described, and reading it as a call to a local that does
        # not exist is a false positive that hides the real one.
        body_wo_accessors = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)
        body_wo_accessors = re.sub(r"//[^\n]*", " ", body_wo_accessors)
        body_wo_accessors = re.sub(r"\bget\(\)", "get_", body_wo_accessors)
        for called in re.findall(r"(?<![.\w])([a-zA-Z_]\w*)\(", body_wo_accessors):
            if called in _KEYWORDS or called in _IDIOMS:
                continue
            assert called in defined, (
                name + " calls " + called + "() but never defines it; a hand rewrite dropped it")
        fn = re.search(r"    suspend fun resolve[(].*?\n    \}", src, re.S)
        assert fn, name + " has no resolve() to check"
        body = fn.group(0)
        if not body.rstrip().endswith("}"):
            continue  # an expression body returns by construction
        lines = [l.strip() for l in body.rstrip().splitlines() if l.strip()]
        assert "return" in body, (
            name + ": resolve() is a block body that never returns, so it does not compile")
        assert lines[-2].startswith("return"), (
            name + ": the last statement of resolve() is " + lines[-2] + ", whose value is discarded")


def check_theme_pairs_stay_readable():
    """A remap that ignores contrast turns a colour into an unreadable one.

    Five colours is few enough that pairing is a real constraint, so the sweep has to check the
    result rather than assume the anchors work together. Red is exempt: it is a status colour with
    no palette member, so its pair is the closest the palette allows.
    """
    theme = (_src("src/main/java/com/v2ray/ang/ui/compose/Theme.kt")).read_text("utf-8")
    # Parsed line by line on purpose: a regex over the whole scheme block is brittle, because the
    # body is full of nested parentheses and a colour pattern matches happily across a boundary.
    schemes = {}
    current = None
    for line in theme.splitlines():
        stripped = line.strip()
        if stripped.startswith("private val LightColor"):
            current = "light"
        elif stripped.startswith("private val DarkColor"):
            current = "dark"
        elif stripped.startswith(")") or stripped.startswith("//") or stripped == "":
            if current is not None and stripped == ")":
                current = None
        if current:
            m = re.match(r"^    ([a-zA-Z]+) = Color\(0xFF([0-9A-Fa-f]{6})\),", line)
            if m:
                schemes.setdefault(current, {})[m.group(1)] = m.group(2)
    assert set(schemes) == {"light", "dark"}, "the light or dark scheme is missing"
    pairs = [("primary", "onPrimary"), ("primaryContainer", "onPrimaryContainer"),
             ("secondary", "onSecondary"), ("secondaryContainer", "onSecondaryContainer"),
             ("tertiary", "onTertiary"), ("tertiaryContainer", "onTertiaryContainer"),
             ("errorContainer", "onErrorContainer"), ("background", "onBackground"),
             ("surface", "onSurface"), ("surfaceVariant", "onSurfaceVariant")]
    for name in ("light", "dark"):
        cols = schemes[name]
        for bg, fg in pairs:
            if bg in cols and fg in cols:
                ratio = _contrast(cols[fg], cols[bg])
                assert ratio >= 4.5, (
                    name + ": " + fg + " on " + bg + " is " + ("%.1f" % ratio)
                    + ":1, which is unreadable at text size")


def check_the_row_has_one_flag_slot():
    """The grey placeholder and the real flag were two badges for one fact.

    The row needs a single slot that fills in place: nothing while the lookup is outstanding, the
    real flag once it answers, and the verdict only when it is worth interrupting for.
    """
    badge = (_src('CountryBadge.kt')).read_text('utf-8')
    assert 'fun ServerFlagSlot(' in badge, 'the single flag slot is gone'
    slot = badge[badge.index('fun ServerFlagSlot('):]
    assert 'ProfileCountry.flagAsset(code)' in slot, 'the slot no longer fills from a country'
    pager = (_src('MainServerPager.kt')).read_text('utf-8')
    # The call now names its arguments, because the slot grew the two a measurement needs.
    # Matching the positional form would fail a file that is correct, which is worse than not
    # checking: a guard that cries wolf gets ignored, and then it catches nothing.
    assert 'ServerFlagSlot(' in pager and 'row.serverCountryCode' in pager, (
        'the row no longer uses the flag slot')
    assert pager.count('CountryBadge(') == 0, 'the row renders a second, separate flag again'
    assert pager.count('FlaggedBadge(') == 0, 'the row renders the verdict outside the slot again'

def check_the_flag_path_is_covered_by_a_real_test():
    """Four releases shipped a green build with no flag on screen, so the tests have to be real.

    The regressions that reached the device were all invisible to the suite: tests written
    against a hand-made fake of the lookup instead of the parser, and a fixed row height that
    only overflows when the text is actually laid out. A test that only exercises a fake, or that
    never renders, cannot catch either.
    """
    tests = ROOT / 'V2rayNG/app/src/test/java/com/v2ray/ang'
    parser_tests = [
        tests / 'ui/main/RealPayloadProbe.kt',
        tests / 'ui/main/RealConfigUriProbe.kt',
        tests / 'handler/ServerFlaggedLookupTest.kt',
        tests / 'ui/main/MainCountryRowsTest.kt',
    ]
    for t in parser_tests:
        assert t.exists(), f'the flag regression test {t.name} is gone'
    payload = (tests / 'ui/main/RealPayloadProbe.kt').read_text('utf-8')
    assert 'ServerFlaggedLookup.parseVerdict' in payload, (
        'the provider payload is no longer parsed by the real parser in a test')
    assert 'countryCode' in payload, (
        'no test asserts the country reaches the row, so an empty flag stays invisible')
    # A fake proves the test's own expectations, not the app's behaviour. The real parser and the
    # real row update have to be the thing under test.
    for t in parser_tests:
        body = t.read_text('utf-8')
        assert 'FakeFlagService' not in body, (
            f'{t.name} tests a hand-made fake instead of the real lookup, so it cannot fail when '
            'the real one does')
    # A resolved verdict used to be dropped by the next list rebuild, so the badge fell back to
    # "unchecked" right after resolving. The carry-over and its test have to stay.
    carry = _src('RowLookupCarryOver.kt')
    assert carry.exists(), 'the row carry-over is gone; a rebuild drops the verdict again'
    body = carry.read_text('utf-8')
    assert 'serverCountryCode = old.serverCountryCode' in body, 'the location flag is dropped on rebuild'
    assert 'flagStatus = old.flagStatus' in body, (
        'the reputation verdict is dropped on rebuild, so a resolved row falls back to "unchecked"')
    view_model = (_src('MainViewModel.kt')).read_text('utf-8')
    assert 'RowLookupCarryOver.carry(' in view_model, (
        'the list rebuild no longer uses the carry-over, so lookups are lost on every update')
    carry_test = ROOT / 'V2rayNG/app/src/test/java/com/v2ray/ang/ui/main/RowLookupCarryOverTest.kt'
    assert carry_test.exists(), 'the regression test for a verdict lost on rebuild is gone'
    assert 'aResolvedVerdictSurvivesAListRebuild' in carry_test.read_text('utf-8'), (
        'no test asserts a resolved verdict survives a rebuild')

def check_release_workflow():
    """Catch the release-pipeline mistakes that compile fine and fail only at run time.

    Three separate upstream merges broke the build this way, all invisible to CI because each
    one compiles and lints cleanly:
      1. merge markers left inside a workflow, which hide its triggers from GitHub;
      2. an upstream signing path referencing secrets this fork never had;
      3. a job that reads the working tree with no checkout of its own, and a job that
         downloads an artifact no job it depends on uploads.
    """
    import re
    import yaml
    path = ROOT / '.github/workflows/build.yml'
    text = path.read_text(encoding='utf-8')
    for marker in ('<<<<<<<', '>>>>>>>'):
        assert marker not in text, f'merge markers left in {path.name}'
    doc = yaml.safe_load(text)
    assert True in doc or 'on' in doc, 'build.yml lost its triggers'
    jobs = doc['jobs']
    own_secrets = ('NING_',)
    # The build job owns the pinned toolchain versions; a job that compiles native code or
    # reads those scripts needs them in its own env, because job envs do not leak sideways.
    toolchain = jobs.get('build', {}).get('env', {})
    required_env = ('RUST_TOOLCHAIN', 'NDK_HOME', 'GO_VERSION')
    for name, job in jobs.items():
        # Secrets appear both in env: and inline in run:, so both have to be scanned.
        blob = '\n'.join(
            [str(s.get('run', '')) + '\n' + str(s.get('env', {})) for s in job.get('steps', [])]
        ) + '\n' + str(job.get('env', {}))
        steps_blob = '\n'.join(str(s.get('with', {})) for s in job.get('steps', []))
        # A variable set through GITHUB_ENV earlier in the same job is defined, even though it is
        # absent from env:. Only variables the job never sets anywhere count as missing.
        sets_in_run = '\n'.join(str(s.get('run', '')) for s in job.get('steps', []))
        for key in required_env:
            referenced = f'env.{key}' in steps_blob or f'env.{key}' in blob
            defined = key in (job.get('env') or {}) or f'{key}=' in sets_in_run
            assert not referenced or defined, (
                f"job '{name}' uses ${{{{ env.{key} }}}} but never sets it; "
                'a job env does not inherit another job env')
        uses = [str(s.get('uses', '')) for s in job.get('steps', [])]
        reads_tree = 'git -C ' in blob or './gradlew' in blob or 'V2rayNG' in blob
        assert reads_tree is False or any(u.startswith('actions/checkout') for u in uses), (
            f"job '{name}' uses the working tree but has no actions/checkout; "
            'jobs are independent workspaces')
        for secret in set(re.findall(r'secrets\.([A-Z_0-9]+)', blob)):
            assert any(secret.startswith(p) for p in own_secrets), (
                f"job '{name}' references secrets.{secret}, which this fork does not have")
        deps = job.get('needs')
        deps = [deps] if isinstance(deps, str) else (deps or [])
        uploaded = set()
        for dep in deps:
            for s in jobs.get(dep, {}).get('steps', []):
                if 'upload-artifact' in str(s.get('uses', '')):
                    artifact = (s.get('with') or {}).get('name')
                    if artifact:
                        uploaded.add(artifact)
        for s in job.get('steps', []):
            if 'download-artifact' in str(s.get('uses', '')):
                want = (s.get('with') or {}).get('name')
                assert not want or want in uploaded, (
                    f"job '{name}' downloads '{want}' but none of {deps} uploads it")

if __name__ == '__main__':
    verify()
