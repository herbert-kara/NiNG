package com.v2ray.ang.vm

import android.app.Application
import android.graphics.Bitmap
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.createSavedStateHandle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.CreationExtras
import com.v2ray.ang.AngApplication
import com.v2ray.ang.AppConfig
import com.v2ray.ang.R
import com.v2ray.ang.dto.ConnectionTestResult
import com.v2ray.ang.dto.GroupMapItem
import com.v2ray.ang.dto.LocateTarget
import com.v2ray.ang.dto.RealPingResult
import com.v2ray.ang.dto.TestServiceMessage
import com.v2ray.ang.dto.entities.ProfileItem
import com.v2ray.ang.dto.entities.ServerAffiliationInfo
import com.v2ray.ang.dto.entities.ServersCache
import com.v2ray.ang.dto.entities.SubscriptionCache
import com.v2ray.ang.enums.EConfigType
import com.v2ray.ang.extension.delay
import com.v2ray.ang.extension.isComplexType
import com.v2ray.ang.extension.matchesPattern
import com.v2ray.ang.extension.moveItem
import com.v2ray.ang.handler.AngConfigManager
import com.v2ray.ang.ui.mobile.main.MainAction
import com.v2ray.ang.ui.mobile.main.MainServiceEvent
import com.v2ray.ang.ui.mobile.main.MainStatus
import com.v2ray.ang.ui.mobile.main.MainTestRequests
import com.v2ray.ang.ui.mobile.main.MainUiState
import com.v2ray.ang.ui.mobile.main.component.ServerGroupUiState
import com.v2ray.ang.ui.mobile.main.component.ServerRowUiModel
import com.v2ray.ang.ui.mobile.main.component.aetherProtocolLabels
import com.v2ray.ang.ui.mobile.main.component.buildServerRowUiModel
import com.v2ray.ang.util.LogUtil
import com.v2ray.ang.util.Utils
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.distinctUntilChanged
import com.v2ray.ang.handler.MmkvManager
import com.v2ray.ang.handler.ProfileCountry
import com.v2ray.ang.handler.ServerCountryLookup
import com.v2ray.ang.handler.SettingsManager
import com.v2ray.ang.handler.FlagStatus
import com.v2ray.ang.handler.ServerFlaggedLookup
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger
import java.util.regex.PatternSyntaxException
import com.v2ray.ang.handler.ExitCountryProbe
import com.v2ray.ang.handler.SubscriptionInfoParser
import com.v2ray.ang.ui.main.RowLookupCarryOver
import com.v2ray.ang.ui.main.applyServerCountry
import com.v2ray.ang.ui.main.applyServerFlag
import com.v2ray.ang.ui.main.runFlagBatch

/**
 * What a finished measurement did to a server, so the row can show the whole verdict rather than
 * only the delay the test used to report.
 */
internal data class TestStatsUpdate(
    val delayMillis: Long,
    val jitterMillis: Long,
    val lossPercent: Int,
    val score: Int,
)

internal fun locateProfileGroupId(subscriptionId: String, groups: List<GroupMapItem>): String? {
    // A blank ID in an imported profile means Default; a blank UI group ID means All.
    val groupId = subscriptionId.ifEmpty { AppConfig.DEFAULT_SUBSCRIPTION_ID }
    return groupId.takeIf { id -> groups.any { it.id == id } }
}

/**
 * Applies a batch-test result to loaded servers.
 *
 * Every field of the update is written together, never the delay alone: a row showing a fresh
 * delay beside the jitter and score of an earlier run describes two different measurements as
 * though they were one, and the score is what the sort order was decided by.
 */
private fun applyTestStatsResults(
    servers: List<ServersCache>,
    updates: Map<String, TestStatsUpdate>,
): List<ServersCache> = servers.map { server ->
    val stats = updates[server.guid]
    if (stats == null) {
        server
    } else {
        server.copy(
            testDelayMillis = stats.delayMillis,
            testJitterMillis = stats.jitterMillis,
            testLossPercent = stats.lossPercent,
            testScore = stats.score,
        )
    }
}

private fun applyTestStatsResultsToRows(
    rows: List<ServerRowUiModel>,
    updates: Map<String, TestStatsUpdate>,
): List<ServerRowUiModel> = rows.map { row ->
    val stats = updates[row.guid]
    if (stats == null) {
        row
    } else {
        row.copy(
            testDelayMillis = stats.delayMillis,
            testJitterMillis = stats.jitterMillis,
            testLossPercent = stats.lossPercent,
            testScore = stats.score,
        )
    }
}

class MainViewModel(
    application: Application,
    private val savedStateHandle: SavedStateHandle,
    // PattNG: the storage and the services, see MainDataSource, which a test replaces.
    private val dataSource: MainDataSource = MainRepository(application as AngApplication),
) : BaseViewModel(application) {

    /**
     * Rows being measured right now, so a second tap on the same row does not stand a second core up.
     *
     * A measurement is a whole core per profile; two of them for one row would race each other and
     * the slower one would win, so the second tap is refused rather than queued.
     */
    private val measuringCountries = java.util.Collections.synchronizedSet(mutableSetOf<String>())

    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO
    private val defaultDispatcher: CoroutineDispatcher = Dispatchers.Default
    private val preloadDispatcher: CoroutineDispatcher = Dispatchers.IO.limitedParallelism(1)

    // ---------- UI state ----------
    private val _uiState = MutableStateFlow(
        MainUiState(
            selectedGroupId = getSelectedSubscriptionId(),
            selectedGuid = getSelectServer(),
            confirmRemove = getConfirmRemove(),
            doubleColumnDisplay = getDoubleColumnDisplay(),
            searchQuery = savedStateHandle[SEARCH_QUERY_KEY] ?: ""
        )
    )
    val uiState: StateFlow<MainUiState> = _uiState.asStateFlow()

    // ---------- Keyword filtering ----------
    private var filterJob: Job? = null

    // ---------- Groups & cache ----------
    private val cacheMutex = Mutex()
    private val groupDataCache = mutableMapOf<String, List<ServersCache>>()
    private val groupUiFlows = ConcurrentHashMap<String, MutableStateFlow<ServerGroupUiState>>()
    // The in-flight walk per group, so switching groups cancels the old one. The walk cannot live
    // inside the collector that starts it: publishing a verdict edits the row list that collector
    // is derived from, and collectLatest would cancel the pass with most of the page unasked.
    private val groupPassJobs = mutableMapOf<String, Job>()
    // The country walk is a separate slot from the verdict walk: sharing one key meant whichever
    // collector emitted last cancelled the batch of the other, so a page could have a verdict with no
    // country or the other way round, depending on which flow settled first.
    private val groupCountryJobs = mutableMapOf<String, Job>()
    private val groupServerFlows = ConcurrentHashMap<String, StateFlow<List<ServersCache>>>()
    private val groupLoadMutexes = ConcurrentHashMap<String, Mutex>()
    private val serverOrderPersistenceJobs = mutableMapOf<String, Job>()

    /**
     * PattNG: per group, the moves asked for and not stored yet, and the groups one of whose moves the storage refused,
     * see [moveServer]. Concurrent, as a move's job may end on the thread its store ended on, as under an unconfined
     * dispatcher.
     */
    private val unstoredMoves = ConcurrentHashMap<String, Int>()
    private val refusedMoveGroups: MutableSet<String> = ConcurrentHashMap.newKeySet()

    /** PattNG: the number the last refusal of a move to be told got, see [MainUiState.moveRefusal]. */
    private val moveRefusals = AtomicInteger()

    /**
     * PattNG: per group, the moves shown, and those settled, stored or refused, see [storeMove]. A reading of a group
     * taken before every move shown was settled is held back, see [updateGroupUi], and the group is shown anew once its
     * moves are, see [moveServer]; [groupsReadEarly] names the groups waiting for that. A move is shown, and a reading
     * shown or held back, under [groupShowLock], one at a time.
     */
    private val shownMoves = ConcurrentHashMap<String, Int>()
    private val settledMoves = ConcurrentHashMap<String, Int>()
    private val groupsReadEarly: MutableSet<String> = ConcurrentHashMap.newKeySet()
    private val groupShowLock = Any()

    /**
     * PattNG: per group, the number the last reading got, in the order the readings were taken, which the cached list,
     * written with it, is too, and the number of the reading shown last: a reading older than the one shown is not
     * shown over it, see [updateGroupUi].
     */
    private val readingNumbers = ConcurrentHashMap<String, Int>()
    private val shownReadings = ConcurrentHashMap<String, Int>()

    private var setupGroupJob: Job? = null
    private var preloadJob: Job? = null
    private var selectedGroupLoadJob: Job? = null
    private var reloadJob: Job? = null
    private var testResultFlushJob: Job? = null
    private val pendingTestResults = linkedMapOf<String, TestStatsUpdate>()

    private val testRequests = MainTestRequests()
    private var bulkTestJob: Job? = null

    private val initialPageReady = CompletableDeferred<Unit>()
    // The country lookup asks the provider through the loopback HTTP port of the app when the
    // tunnel is up, the same route the (DE) line of the connection panel uses and the one that works on
    // a network where the providers refuse a direct request. The port and its credentials are read
    // here, at the one call site that runs on a device, because reading them inside the lookup
    // would put a settings-store read on its construction and every unit test would fail on it.
    private val serverCountries = ServerCountryLookup(
        // No tunnel. The (DE) of the panel asks through the loopback because it asks *without* an
        // address -- it describes the exit the user is currently standing behind. This lookup asks
        // *with* the address: the {ip} of the endpoint of the row, so the answer is that
        // endpoint's country whichever route carries the question. Routing it through the
        // loopback made every lookup fail with ConnectException whenever the service was not
        // listening, which is to say whenever the user had not connected yet -- the one moment a
        // flag is wanted.
        //
        // The recorder goes through a seam because LogUtil reads the log level from the settings
        // store, and calling it from inside the lookup made every unit test fail on
        // MMKV.initialize() instead of running.
        onOutcome = { outcome ->
            // DIAGNOSTIC: the outcome is reported without the address, because the address is
            // the credential half of the endpoint. The length and shape are enough to tell a
            // rejected hostname from a resolved one, and enough to see which rows never arrive.
            LogUtil.w(
                AppConfig.TAG,
                "country lookup ${if (outcome.hit) "hit" else "miss"} " +
                    "keyLen=${outcome.keyLength} ip=${outcome.resolvedIp != null} " +
                    "literal=${outcome.literal} " +
                    "why=${outcome.reasons.joinToString(",").ifEmpty { "-" }}"
            )
        },
    )
    private val serverFlags = ServerFlaggedLookup(publicIpOf = { serverCountries.publicIpOf(it) })

    /** The one-line record of a walk: how many rows were asked, and whether it finished. */
    private fun walkLog(kind: String) = { started: Boolean, targets: Int, force: Boolean ->
        LogUtil.w(
            AppConfig.TAG,
            "flag walk $kind ${if (started) "start" else "done"} targets=$targets force=$force"
        )
    }

    /** True while a pass is in flight, so the button can show that a tap was received. */
    private val flagRefreshRunning = MutableStateFlow(false)

    /** The manual pass. Kept apart from the automatic one so a tap cannot cancel a walk in progress. */
    private var flagRefreshJob: Job? = null
    val isRefreshingFlags: StateFlow<Boolean> = flagRefreshRunning.asStateFlow()

    /**
     * PattNG: the names the Aether editor gives the WARP protocols, which the rows of Aether profiles show. Declared
     * before init, whose work off the main thread reads it: a delegate declared after it may not be there yet.
     */
    private val aetherProtocolLabel by lazy {
        aetherProtocolLabels(
            getStringArray(R.array.aether_protocol_entries),
            getStringArray(R.array.aether_protocol_values),
        )
    }

    internal suspend fun awaitInitialProfilePage() = initialPageReady.await()

    // ---------- Service events ----------
    init {
        collectServerCountries()
        collectServerFlags()
        collectServiceEvents()
        setupGroupTab()
    }

    /**
     * Reputation verdicts and the location flag, which the same response carries for the same
     * address. [forceFlagRefresh] makes the batch re-query the provider instead of replaying a
     * cached verdict up to a day old.
     *
     * the provider is rate limited, so restarting mid-page would leave the last rows unresolved
     * and the button would look inert even though the click arrived. The pending tap is honoured
     * by the pass that is already running.
     */
    private fun collectServerFlags() {
        viewModelScope.launch {
            uiState.map { it.selectedGroupId }.distinctUntilChanged().collectLatest { groupId ->
                LogUtil.w(AppConfig.TAG, "flag init: verdict walk on group len=${groupId.length}")
                // Only the row list drives this collector. The refresh counter used to be a second
                // combine input, which meant every tap published a new value and collectLatest
                // cancelled the pass that was already running: each click restarted the walk from
                // the first row, no row was ever reached twice within a pass, and the button
                // looked completely inert. A tap is now handled by its own job below, and a pass
                // that is under way is never cancelled by a later one.
                serverGroupState(groupId).map { state ->
                    state.rows.mapNotNull { row ->
                        row.profile.server?.takeIf { !row.profile.configType.isComplexType() }
                            ?.let { row.guid to it }
                    }.take(128)
                }.distinctUntilChanged().collectLatest { targets ->
                    LogUtil.w(AppConfig.TAG, "flag init: verdict targets=" + targets.size +
                        " rows=" + mutableServerGroupState(groupId).value.rows.size)
                    // The pass has to survive its own publishes. collectLatest tears down the block
                    // on the next emission, and publishing a verdict edits the row list, which is
                    // what this flow is built from: the first row answered, its own answer changed
                    // `targets`, and the pass was cancelled with three rows still unasked. So the
                    // walk runs in a child job that this collector does not own, and the
                    // cancellation that matters -- a different group -- still lands on it.
                    val pass = viewModelScope.launch(ioDispatcher) {
                        try {
                            runFlagBatch(
                                targets = targets.toList(),
                                force = false,
                                lookup = { address, force ->
                                    serverFlags.resolve(address, force)
                                },
                                publish = { guid, address, verdict ->
                                    publishVerdict(groupId, guid, address, verdict.status, verdict.countryCode)
                                },
                                onWalk = walkLog("verdict"),
                            )
                        } finally {
                            flagRefreshRunning.value = false
                        }
                    }
                    groupPassJobs[groupId]?.cancel()
                    groupPassJobs[groupId] = pass
                }
            }
        }
    }

    /**
     * Re-query the provider for every visible row, from scratch.
     *
     * This is the body of a latency test. The user measures the delays and then reads the page,
     * so the flags have to be right for that moment: a verdict cached before the test can be
     * about an address that has since changed, so the provider is asked again and every row is
     * re-asked rather than served from the cache.
     *
     * It replaces whatever pass was running instead of competing with it, because the newest
     * measurement is the one the page has to reflect. A test that arrives a moment later starts
     * its own pass and the older one is dropped, which keeps a slow first pass from overwriting
     * a fresh answer with a stale one.
     */
    private fun refreshFlags() {
        flagRefreshJob?.cancel()
        flagRefreshJob = viewModelScope.launch(ioDispatcher) {
            val groupId = uiState.value.selectedGroupId
            try {
                flagRefreshRunning.value = true
                serverFlags.invalidate()
                val targets = mutableServerGroupState(groupId).value.rows
                    .filter { !it.profile.configType.isComplexType() }
                    .mapNotNull { row -> row.profile.server?.let { row.guid to it } }
                    .take(128)
                runFlagBatch(
                    targets = targets,
                    force = true,
                    lookup = { address, force -> serverFlags.resolve(address, force) },
                    publish = { guid, address, verdict ->
                        publishVerdict(groupId, guid, address, verdict.status, verdict.countryCode)
                    },
                    onWalk = walkLog("refresh-verdict"),
                )
                // The fallback providers only run where the verdict did not name a country, and
                // they never overwrite a country the verdict already reported.
                runFlagBatch(
                    targets = targets,
                    force = true,
                    lookup = { address, _ -> serverCountries.resolve(address)?.let { CountryOnly(it) } },
                    publish = { guid, address, country ->
                        publishCountry(groupId, guid, address, country.value)
                    },
                    onWalk = walkLog("refresh-country"),
                )
            } finally {
                flagRefreshRunning.value = false
            }
        }
    }

    /** Carries a bare country code through the generic batch shape. */
    private data class CountryOnly(val value: String)

    private fun collectServerCountries() {
        viewModelScope.launch {
            uiState.map { it.selectedGroupId }.distinctUntilChanged().collectLatest { groupId ->
                LogUtil.w(AppConfig.TAG, "flag init: country walk on group len=${groupId.length}")
                serverGroupState(groupId).map { state ->
                    state.rows.mapNotNull { row ->
                        row.profile.server?.takeIf { !row.profile.configType.isComplexType() }
                            ?.let { row.guid to it }
                    }.take(128)
                }.distinctUntilChanged().collectLatest { targets ->
                    LogUtil.w(AppConfig.TAG, "flag init: country targets=" + targets.size +
                        " rows=" + mutableServerGroupState(groupId).value.rows.size)
                    // Same cancellation trap as the verdict walk, and the same answer: the batch
                    // runs in a job this collector does not own. It was a plain `for` as well, so a
                    // full page of eight addresses paid the pacing gap eight times over and the last
                    // row was seconds behind the first; the shared walk bounds the concurrency
                    // instead and publishes each answer as it arrives.
                    val pass = viewModelScope.launch(ioDispatcher) {
                        runFlagBatch(
                            targets = targets.toList(),
                            force = false,
                            lookup = { address, _ ->
                                serverCountries.resolve(address)?.let { CountryOnly(it) }
                            },
                            publish = { guid, address, country ->
                                publishCountry(groupId, guid, address, country.value)
                            },
                            onWalk = walkLog("country"),
                        )
                    }
                    groupCountryJobs[groupId]?.cancel()
                    groupCountryJobs[groupId] = pass
                }
            }
        }
    }

    private fun collectServiceEvents() {
        viewModelScope.launch {
            dataSource.mainServiceEvent.collect { event ->
                handleServiceEvent(event)
            }
        }
    }

    /**
     * Re-query the reputation provider for the visible page. The verdict response also carries
     * the country of the address it was asked about, so this is the single source for both the
     * verdict and the location flag; a tap therefore refreshes everything the row shows.
     */
    private fun handleServiceEvent(event: MainServiceEvent) {
        when (event) {
            MainServiceEvent.StateRunning -> updateRunningState(true, clearTestingText = false)
            MainServiceEvent.StateNotRunning -> updateRunningState(false, clearTestingText = false)
            MainServiceEvent.StateStartSuccess -> {
                toastSuccess(R.string.toast_services_success)
                updateRunningState(true)
            }

            is MainServiceEvent.StateStartFailure -> {
                // The daemon attaches a reason only when it is a localized resource string, e.g.
                // the Aether core stopping or missing on this ABI; the generic text is the fallback.
                if (!event.message.isNullOrBlank()) {
                    toastError(event.message)
                } else {
                    toastError(R.string.toast_services_failure)
                }
                updateRunningState(false)
            }

            is MainServiceEvent.StateConnecting -> {
                if (uiState.value.isRunning) {
                    _uiState.update { it.copy(status = MainStatus.Connecting(event.message)) }
                }
            }

            MainServiceEvent.StateStopSuccess -> updateRunningState(false)
            is MainServiceEvent.MeasureDelayResult -> {
                // PattNG: the delay, then the IP lookup, of this request only; a late reply to an older one changes nothing.
                if (!uiState.value.isRunning) return
                val tested = testRequests.answerCurrent(event.requestId) ?: return
                // The country on this result is the one the connection actually exited in: the
                // core was started on this profile, and SpeedtestManager asked through it. A row
                // filled from DNS answers for whatever a CDN or relay put in front of the server,
                // which is the country of the intermediary and not of the server. So the measured
                // country is the one that goes on the row, and it is the same value the panel
                // shows at the bottom.
                applyMeasuredCountry(tested.serverGuid, event.result.country)
                _uiState.update { it.copy(isTesting = testRequests.isTesting, status = MainStatus.ConnectionTest(event.result)) }
            }

            is MainServiceEvent.MeasureConfigSuccess -> {
                val request = testRequests.bulk?.takeIf { it.id == event.requestId } ?: return
                queueTestResult(event.result, request)
            }

            is MainServiceEvent.MeasureConfigNotify -> {
                if (event.requestId == testRequests.bulk?.id) {
                    _uiState.update { it.copy(status = MainStatus.TestProgress(event.progress)) }
                }
            }

            is MainServiceEvent.MeasureConfigFinish -> {
                val request = testRequests.bulk?.takeIf { it.id == event.requestId } ?: return
                val scheduledFlush = testResultFlushJob
                testResultFlushJob = viewModelScope.launch {
                    scheduledFlush?.cancelAndJoin()
                    if (testRequests.bulk?.id != request.id) return@launch
                    flushPendingTestResults(request)
                    onTestsFinished(request.id)
                }
            }

            is MainServiceEvent.MeasureDelayCancelled -> {
                // PattNG: a test cancelled before its delay came in ends; a cancelled IP lookup leaves the delay shown.
                if (testRequests.completeCurrent(event.requestId) != null) resetTestStatus()
            }

            is MainServiceEvent.MeasureConfigCancelled -> onTestsFinished(event.requestId, cancelled = true)

            MainServiceEvent.ServersChanged -> setupGroupTab(forceRefresh = true)
            MainServiceEvent.SubUpdateFinish -> {
                setupGroupTab(forceRefresh = true)
            }
        }
    }

    private fun queueTestResult(result: RealPingResult, request: MainTestRequests.Bulk) {
        // The whole verdict is queued, not just the delay: the row's stability numbers and the
        // score the list will be sorted by come from this same run, and a later partial update
        // would leave them describing a measurement the row no longer shows.
        pendingTestResults[result.guid] = TestStatsUpdate(
            delayMillis = result.delayMillis,
            jitterMillis = result.jitterMillis,
            lossPercent = result.lossPercent,
            score = result.score,
        )
        if (testResultFlushJob?.isActive == true) return

        testResultFlushJob = viewModelScope.launch {
            while (pendingTestResults.isNotEmpty()) {
                delay(TEST_RESULT_FLUSH_INTERVAL_MS)
                flushPendingTestResults(request)
            }
        }
    }

    private suspend fun flushPendingTestResults(request: MainTestRequests.Bulk) {
        if (pendingTestResults.isEmpty()) return
        if (testRequests.bulk?.id != request.id) return

        val updates = cacheMutex.withLock {
            val drained = pendingTestResults.toMap()
            pendingTestResults.clear()
            groupDataCache[request.groupId]?.let { cached ->
                groupDataCache[request.groupId] = applyTestStatsResults(cached, drained)
            }
            drained
        }
        if (updates.isEmpty()) return
        if (testRequests.bulk?.id != request.id) return
        mutableServerGroupState(request.groupId).update { current ->
            current.copy(
                servers = applyTestStatsResults(current.servers, updates),
                rows = applyTestStatsResultsToRows(current.rows, updates),
            )
        }
        // A measured delay is the moment the user is actually looking at a row, so the lookup for
        // exactly those rows runs here instead of waiting for the whole page to be walked one
        // address at a time. Without this the badge stayed on "unchecked" until a later pass
        // happened to reach the same address, which is what made the flag look broken.
        resolveLookupsFor(request.groupId, updates.keys)
    }
    /**
     * Resolve the flags for exactly the rows whose delay was just measured.
     *
     * This runs the same concurrent walk as a full refresh, over the rows that were measured
     * rather than the whole page, and it re-queries the provider instead of replaying the cache:
     * a verdict cached before the test can describe an address that has since changed, which is
     * exactly what the user is looking at.
     */
    private fun resolveLookupsFor(groupId: String, guids: Set<String>) {
        if (guids.isEmpty()) return
        viewModelScope.launch(ioDispatcher) {
            val targets = mutableServerGroupState(groupId).value.rows
                .filter { it.guid in guids && !it.profile.configType.isComplexType() }
                .mapNotNull { row -> row.profile.server?.let { row.guid to it } }
            if (uiState.value.selectedGroupId != groupId) return@launch
            // One walk, not two. The verdict response already carries the country for the same
            // address, so the fallback providers only run for the rows the verdict did not
            // resolve, instead of re-asking every address twice under two rate limiters.
            runFlagBatch(
                targets = targets,
                force = true,
                lookup = { address, force -> serverFlags.resolve(address, force) },
                publish = { guid, address, verdict ->
                    publishVerdict(groupId, guid, address, verdict.status, verdict.countryCode)
                },
            )
            runFlagBatch(
                targets = targets,
                force = true,
                lookup = { address, _ -> serverCountries.resolve(address)?.let { CountryOnly(it) } },
                publish = { guid, address, country ->
                    publishCountry(groupId, guid, address, country.value)
                },
            )
        }
    }

    private suspend fun publishVerdict(
        groupId: String,
        guid: String,
        address: String,
        status: FlagStatus,
        country: String?,
    ) = withContext(Dispatchers.Main.immediate) {
        if (uiState.value.selectedGroupId != groupId) return@withContext
        mutableServerGroupState(groupId).update { state ->
            state.copy(
                rows = applyServerFlag(state.rows, guid, address, status, country)
            )
        }
    }

    private suspend fun publishCountry(groupId: String, guid: String, address: String, country: String) =
        withContext(Dispatchers.Main.immediate) {
            if (uiState.value.selectedGroupId != groupId) return@withContext
            mutableServerGroupState(groupId).update { state ->
                state.copy(rows = applyServerCountry(state.rows, guid, address, country))
            }
        }

    /**
     * Put the country a real connection exited in onto the row that connection belonged to.
     *
     * This is the same reading the connection panel shows at the bottom, and it is deliberately
     * the only one that can put a country on a row. The other source resolves a name and asks a
     * geoip service about the address it got back, which behind a CDN, a relay or any other
     * intermediary is the address of the intermediary: the flag was real, and it belonged to the wrong
     * machine. A measured exit answers a different question -- the country the traffic came out in
     * -- so it is the one that describes the server the user would actually connect to.
     *
     * A measurement replaces whatever the row showed. Keeping the older value would leave a row
     * that is known to be wrong on display, which is worse than a row that briefly had none.
     */
    private fun applyMeasuredCountry(guid: String?, country: String?) {
        val code = ProfileCountry.normalize(country) ?: return
        val groupId = uiState.value.selectedGroupId
        mutableServerGroupState(groupId).update { state ->
            state.copy(rows = state.rows.map { row ->
                if (row.guid != guid) row
                else if (row.serverCountryCode == code) row
                else row.copy(serverCountryCode = code)
            })
        }
    }

    /**
     * Measures the country this one profile exits from and puts it on its row.
     *
     * The list fills its flags by asking about the address behind a hostname, which is cheap and
     * wrong behind a CDN: the answer names the edge, not the server. This stands the profile up,
     * asks from inside it, and replaces the row with what it reads. It is one profile at a time on
     * purpose -- each measurement brings a whole core up, so the whole list at once would take
     * minutes and the user asked for one row.
     *
     * A measurement that comes back with nothing leaves the row as it was. A row that briefly has
     * no flag is a row the user can see is unmeasured; a row that has quietly changed to a
     * neighbouring country is a row the user cannot.
     */
    fun measureCountryOf(guid: String) {
        if (measuringCountries.contains(guid)) return
        measuringCountries.add(guid)
        viewModelScope.launch {
            try {
                // The application from the ViewModel base: `application` is private in AndroidViewModel,
                // so a member function reaches it through the accessor.
                val code = ExitCountryProbe.countryOf(getApplication<Application>(), guid)
                if (code != null) applyMeasuredCountry(guid, code)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                // A profile that cannot be stood up keeps the flag it already had -- but the
                // failure is named, because a silent catch here is what made a button that did
                // nothing look identical to a button that was never wired.
                LogUtil.w("NiNG-country-probe", "measure failed, ${e.javaClass.simpleName}")
            } finally {
                measuringCountries.remove(guid)
            }
        }
    }

    /** True while this row is being measured, so the row can show that it is busy. */
    fun isMeasuringCountry(guid: String): Boolean = measuringCountries.contains(guid)

    internal fun formatStatus(status: MainStatus): String = when (status) {
        MainStatus.Disconnected -> getString(R.string.connection_not_connected)
        MainStatus.Connected -> getString(R.string.connection_connected)
        is MainStatus.Connecting -> status.message
        MainStatus.Testing -> getString(R.string.connection_test_testing)
        is MainStatus.TestProgress -> getString(
            R.string.connection_running_task_left,
            status.progress
        )

        is MainStatus.ConnectionTest -> formatConnectionTestResult(status.result)
    }

    private fun formatConnectionTestResult(result: ConnectionTestResult): String {
        val status = if (result.delayMillis >= 0) {
            val delay = getString(R.string.server_test_delay_value, result.delayMillis)
            getString(R.string.connection_test_available, delay)
        } else {
            val detail = result.errorMessage.ifBlank {
                getString(R.string.connection_test_empty_message)
            }
            getString(R.string.connection_test_error, detail)
        }

        if (result.delayMillis < 0 || (result.country == null && result.ipAddress == null)) {
            return status
        }

        val unknown = getString(R.string.value_unknown)
        return "$status\n(${result.country ?: unknown}) ${result.ipAddress ?: unknown}"
    }

    // ---------- Public state accessors ----------
    fun serversForGroup(groupId: String): StateFlow<List<ServersCache>> =
        groupServerFlows.computeIfAbsent(groupId) {
            val groupState = mutableServerGroupState(groupId)
            groupState
                .map { it.servers }
                .stateIn(
                    scope = viewModelScope,
                    started = SharingStarted.WhileSubscribed(stopTimeoutMillis = 5_000),
                    initialValue = groupState.value.servers,
                )
        }

    internal fun serverGroupState(groupId: String): StateFlow<ServerGroupUiState> =
        mutableServerGroupState(groupId).asStateFlow()

    private fun mutableServerGroupState(groupId: String): MutableStateFlow<ServerGroupUiState> =
        groupUiFlows.computeIfAbsent(groupId) { MutableStateFlow(ServerGroupUiState()) }

    private fun currentServers(): List<ServersCache> =
        mutableServerGroupState(uiState.value.selectedGroupId).value.servers

    // ---------- Action handler ----------
    fun onAction(action: MainAction) {
        when (action) {
            MainAction.Initialize -> initialize()
            MainAction.RefreshServiceState -> queryServiceState()
            MainAction.RefreshGroups -> setupGroupTab(forceRefresh = true)
            // A latency test and a flag check are the same action: the user measures and then
            // reads the page, so the flags are resolved alongside the test rather than on a
            // timer of their own that can be minutes behind the measurement.
            MainAction.TestAllServers -> { refreshFlags(); testAllRealPing(true) }
            MainAction.TestRealAllServers -> { refreshFlags(); testAllRealPing() }
            MainAction.RemoveAllServers -> removeAllServerAsync()
            MainAction.RemoveDuplicateServers -> removeDuplicateServerAsync()
            MainAction.RemoveInvalidServers -> removeInvalidServerAsync()
            MainAction.SortByTestResults -> sortByTestResultsAsync()
            MainAction.UpdateSubscriptions -> updateSubscriptionsOnly(uiState.value.selectedGroupId.ifEmpty { null })
            MainAction.ExportAll -> exportAllAsync()
            is MainAction.SelectGroup -> subscriptionIdChanged(action.groupId)
            is MainAction.SelectServer -> updateSelectedGuid(action.guid)
            is MainAction.RemoveServer -> removeServerAndRefresh(action.guid)
            is MainAction.MoveServer -> moveServer(action.groupId, action.fromGuid, action.toGuid)
            is MainAction.Search -> filterConfig(action.query)
            is MainAction.ImportBatchConfig -> importBatchConfig(action.configText)
            MainAction.ImportClipboard -> importClipboardAsync()
            is MainAction.ShareClipboard -> {
                AngConfigManager.share2Clipboard(app, action.guid)
            }

            is MainAction.ShareFullContent -> shareFullContentAsync(action.guid)
            is MainAction.LocateHandled -> consumeLocateTarget(action.target)
            is MainAction.MoveRefusalShown -> _uiState.update {
                if (it.moveRefusal == action.refusal) it.copy(moveRefusal = null) else it
            }
            is MainAction.ShareQRCode -> {
                val bitmap = share2QRCode(action.guid)
                _uiState.update { it.copy(shareQRCodeBitmap = bitmap) }
            }

            MainAction.DismissQRCodeDialog -> {
                _uiState.update { it.copy(shareQRCodeBitmap = null) }
            }

            MainAction.Exit,
            MainAction.ToggleService,
            MainAction.TestCurrentServer,
            MainAction.ImportQRcode,
            MainAction.ImportConfigLocal,
            is MainAction.ImportManually,
            MainAction.RestartService,
            is MainAction.SetBalancer,
            MainAction.LocateSelectedServer,
            is MainAction.EditServer,
            is MainAction.CopyDonationAddress,
            MainAction.OpenAuthorTelegram -> {
                // Handled by Activity via its onAction lambda
            }
        }
    }

    // ---------- Initialization ----------
    fun initialize() {
        viewModelScope.launch(preloadDispatcher) {
            try {
                initialPageReady.await()
                delay(32)
                initAssets()
                syncSubscriptions()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                LogUtil.e(AppConfig.TAG, "Main background initialization failed", error)
            }
        }
    }

    fun refreshUiSettings() {
        _uiState.update {
            it.copy(
                confirmRemove = getConfirmRemove(),
                doubleColumnDisplay = getDoubleColumnDisplay()
            )
        }
    }

    // ---------- Group & server loading ----------
    private suspend fun buildServersCache(guids: List<String>): List<ServersCache> =
        guids.mapNotNull { guid ->
            currentCoroutineContext().ensureActive()
            val profile = decodeServerConfig(guid) ?: return@mapNotNull null
            val affiliation = decodeAffiliationInfo(guid)
            ServersCache(
                guid = guid,
                profile = profile.copy(),
                testDelayMillis = affiliation?.testDelayMillis ?: 0L,
                testJitterMillis = affiliation?.testJitterMillis ?: -1L,
                testLossPercent = affiliation?.testLossPercent ?: -1,
                testScore = affiliation?.testScore ?: -1,
            )
        }

    /**
     * PattNG: the servers of a group as read, with how many of its moves were settled then, and the number of the reading,
     * see [updateGroupUi].
     */
    private class GroupReading(val servers: List<ServersCache>, val settledMoves: Int, val number: Int)

    private suspend fun loadGroup(
        groupId: String,
        forceRefresh: Boolean = false
    ): GroupReading {
        val loadMutex = groupLoadMutexes.computeIfAbsent(groupId) { Mutex() }
        return loadMutex.withLock {
            if (!forceRefresh) {
                // PattNG: as a reading, with how many of the group's moves were settled when it was cached, and the number of
                // the reading it is, as [filterConfig] takes it.
                val cached = cacheMutex.withLock {
                    groupDataCache[groupId]?.let { GroupReading(it, settledMoves.getOrDefault(groupId, 0), readingNumbers.getOrDefault(groupId, 0)) }
                }
                if (cached != null) return@withLock cached
            }
            val servers = buildServersCache(getServerGuidList(groupId))
            currentCoroutineContext().ensureActive()
            // PattNG: under the group's load lock, which a move is stored under too, see [storeMove], and numbered in turn.
            cacheMutex.withLock {
                groupDataCache[groupId] = servers
                val number = readingNumbers.merge(groupId, 1, Int::plus)!!
                GroupReading(servers, settledMoves.getOrDefault(groupId, 0), number)
            }
        }
    }

    private fun applyKeywordFilter(servers: List<ServersCache>, filter: String): List<ServersCache> {
        val keyword = filter.trim()
        if (keyword.isEmpty()) return servers
        val regex = try {
            Regex(keyword, RegexOption.IGNORE_CASE)
        } catch (_: PatternSyntaxException) {
            return servers
        }
        return servers.filter { cache ->
            val profile = cache.profile
            profile.remarks.matchesPattern(regex, keyword) ||
                    profile.description.orEmpty().matchesPattern(regex, keyword) ||
                    profile.server.orEmpty().matchesPattern(regex, keyword) ||
                    profile.configType.name.matchesPattern(regex, keyword)
        }
    }

    /**
     * Shows [reading] of the group [groupId]. PattNG: as [readingFate] decides: not over a newer reading shown, and not
     * when a move of the group was shown that was not settled when the group was read, which the reading would undo on
     * the screen; the group is then shown anew once its moves are settled, see [moveServer], or at once when they are
     * by now. Nor when the search changed while it was filtered: the group is then read and filtered anew.
     */
    private fun updateGroupUi(groupId: String, reading: GroupReading) {
        val filter = uiState.value.searchQuery
        val filteredServers = applyKeywordFilter(reading.servers, filter)
        val state = ServerGroupUiState(
            servers = filteredServers,
            rows = buildServerRows(groupId, filteredServers),
            isFiltered = filter.trim().isNotEmpty()
        )
        val readAgain = synchronized(groupShowLock) {
            val fate = readingFate(
                number = reading.number,
                lastShown = shownReadings.getOrDefault(groupId, 0),
                settledWhenRead = reading.settledMoves,
                shownMoves = shownMoves.getOrDefault(groupId, 0),
                unsettledMoves = unstoredMoves.getOrDefault(groupId, 0),
                filteredAsSearched = filter == uiState.value.searchQuery,
            )
            when (fate) {
                ReadingFate.SHOW -> {
                    shownReadings[groupId] = reading.number
                    // NiNG: every list update rebuilds the rows from the profile, and a rebuilt row starts
                    // with no country and no verdict. The lookup results are per address, so they are
                    // carried over by RowLookupCarryOver; previously only the country was, and the
                    // verdict was dropped on every rebuild. Any ping test or list refresh then reset
                    // the reputation badge to "unchecked" a moment after it had resolved, which is why
                    // the rows showed a verdict that never stuck.
                    mutableServerGroupState(groupId).update { previous ->
                        state.copy(rows = RowLookupCarryOver.carry(state.rows, previous.rows))
                    }
                }
                ReadingFate.HOLD_UNTIL_SETTLED -> groupsReadEarly += groupId
                ReadingFate.OVERTAKEN, ReadingFate.READ_AGAIN -> Unit
            }
            fate == ReadingFate.READ_AGAIN
        }
        if (readAgain) viewModelScope.launch { showGroupAnew(groupId) }
    }

    /** PattNG: reads the group [groupId] anew and shows it, see [updateGroupUi]. */
    private suspend fun showGroupAnew(groupId: String) {
        val reading = withContext(ioDispatcher) { loadGroup(groupId) }
        withContext(defaultDispatcher) { updateGroupUi(groupId, reading) }
    }

    private fun buildServerRows(groupId: String, servers: List<ServersCache>): List<ServerRowUiModel> {
        val subscriptionRemarks = if (groupId.isEmpty()) {
            servers.asSequence()
                .map { it.profile.subscriptionId }
                .filter { it.isNotEmpty() }
                .distinct()
                .associateWith { subscriptionId ->
                    decodeSubscription(subscriptionId)?.remarks.orEmpty()
                }
        } else {
            emptyMap()
        }
        return servers.map { server ->
            buildServerRowUiModel(
                server = server,
                subscriptionRemarks = subscriptionRemarks[server.profile.subscriptionId].orEmpty(),
                aetherProtocolLabel = aetherProtocolLabel,
            )
        }
    }

    private fun resolveSelectedGroup(groups: List<GroupMapItem>): String {
        val current = uiState.value.selectedGroupId
        val resolved = when {
            groups.isEmpty() -> ""
            groups.any { it.id == current } -> current
            else -> groups.first().id
        }
        if (resolved != current) {
            setSelectedSubscriptionId(resolved)
        }
        return resolved
    }

    private fun radialPreloadOrder(groups: List<GroupMapItem>, selectedIndex: Int): List<String> {
        if (groups.isEmpty()) return emptyList()
        val result = ArrayList<String>((groups.size - 1).coerceAtLeast(0))
        for (distance in 1 until groups.size) {
            val right = selectedIndex + distance
            val left = selectedIndex - distance
            if (right in groups.indices) result += groups[right].id
            if (left in groups.indices) result += groups[left].id
        }
        return result
    }

    fun setupGroupTab(forceRefresh: Boolean = false): Job {
        setupGroupJob?.cancel()
        preloadJob?.cancel()
        selectedGroupLoadJob?.cancel()

        return viewModelScope.launch(ioDispatcher) {
            try {
                if (forceRefresh) {
                    cacheMutex.withLock { groupDataCache.clear() }
                }
                val groups = getSubscriptions().map {
                    GroupMapItem(
                        id = it.guid,
                        remarks = it.subscription.remarks,
                    )
                }
                val selectedGroup = resolveSelectedGroup(groups)
                val validIds = groups.mapTo(HashSet()) { it.id }
                groupUiFlows.keys.removeAll { it !in validIds }
                groupServerFlows.keys.removeAll { it !in validIds }
                groupLoadMutexes.keys.removeAll { it !in validIds }

                _uiState.update {
                    it.copy(
                        groups = groups,
                        selectedGroupId = selectedGroup,
                        selectedGuid = getSelectServer(),
                    )
                }
                groups.forEach { mutableServerGroupState(it.id) }

                if (groups.isEmpty()) {
                    cacheMutex.withLock { groupDataCache.clear() }
                    return@launch
                }

                val selectedServers = loadGroup(selectedGroup, forceRefresh)
                updateGroupUi(selectedGroup, selectedServers)

                if (!initialPageReady.isCompleted) {
                    initialPageReady.complete(Unit)
                }

                val selectedIndex =
                    groups.indexOfFirst { it.id == selectedGroup }.coerceAtLeast(0)
                val preloadOrder = radialPreloadOrder(groups, selectedIndex)
                preloadJob = viewModelScope.launch(preloadDispatcher) {
                    preloadOrder.forEach { groupId ->
                        ensureActive()
                        delay(32)
                        val servers = loadGroup(groupId, forceRefresh)
                        updateGroupUi(groupId, servers)
                    }
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                LogUtil.e(AppConfig.TAG, "Failed to set up group tabs", error)
            } finally {
                if (!initialPageReady.isCompleted) {
                    initialPageReady.complete(Unit)
                }
            }
        }.also { setupGroupJob = it }
    }

    // ---------- Business actions (coroutine-based) ----------
    private fun importClipboardAsync() {
        try {
            val text = Utils.getClipboard(app)
            importBatchConfig(text)
        } catch (e: Exception) {
            LogUtil.e(AppConfig.TAG, "Failed to import config from clipboard", e)
            toastError(R.string.toast_failure)
        }
    }

    private fun shareFullContentAsync(guid: String) {
        launchLoading {
            val result = withContext(ioDispatcher) {
                AngConfigManager.shareFullContent2Clipboard(app, guid)
            }
            if (result == 0) toastSuccess(R.string.toast_success)
            else toastError(R.string.toast_failure)
        }
    }

    private fun importBatchConfig(configText: String) {
        launchLoading {
            withContext(ioDispatcher) {
                try {
                    val (count, countSub) = importBatchConfigFromText(
                        configText, uiState.value.selectedGroupId, true
                    )
                    when {
                        count > 0 -> {
                            toast(getString(R.string.title_import_config_count, count))
                            setupGroupTab(forceRefresh = true)
                        }

                        countSub > 0 -> setupGroupTab(forceRefresh = true)
                        else -> toastError(R.string.toast_failure)
                    }
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (e: Exception) {
                    LogUtil.e(AppConfig.TAG, "Failed to import batch config", e)
                    toastError(R.string.toast_failure)
                }
            }
        }
    }

    fun updateSubscriptionsOnly(subId: String? = null) {
        SubscriptionUpdateViewModel(app).updateSubscriptionsOnly(
            subId = subId,
            onLoadingStateChanged = { loading -> setLoading(loading) },
            onUpdated = {
                onAction(MainAction.RefreshGroups)
                refreshSelectedGuid()
            }
        )
    }

    private fun exportAllAsync() {
        launchLoading {
            withContext(ioDispatcher) {
                try {
                    val groupId = uiState.value.selectedGroupId
                    val list = if (groupId.isEmpty() && uiState.value.searchQuery.isEmpty()) {
                        getServerGuidList("")
                    } else {
                        currentServers().map { it.guid }
                    }
                    val ret = shareNonCustomConfigsToClipboard(list)
                    if (ret > 0) {
                        toast(getString(R.string.title_export_config_count, ret))
                    } else {
                        toastError(R.string.toast_failure)
                    }
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (e: Exception) {
                    LogUtil.e(AppConfig.TAG, "Export failed", e)
                    toastError(R.string.toast_failure)
                }
            }
        }
    }

    private fun removeAllServerAsync() {
        launchLoading {
            withContext(ioDispatcher) {
                try {
                    val count =
                        if (uiState.value.selectedGroupId.isEmpty() && uiState.value.searchQuery.isEmpty()) {
                            removeAllServer()
                        } else {
                            // PattNG: what the storage removed, a profile it refused to remove staying.
                            currentServers().count { removeServer(it.guid) }
                        }
                    viewModelScope.launch(ioDispatcher) {
                        cacheMutex.withLock { groupDataCache.clear() }
                    }
                    setupGroupTab(forceRefresh = true)
                    toast(getString(R.string.title_del_config_count, count))
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (e: Exception) {
                    LogUtil.e(AppConfig.TAG, "Delete all failed", e)
                    toastError(R.string.toast_failure)
                }
            }
        }
    }

    private fun removeDuplicateServerAsync() {
        launchLoading {
            withContext(ioDispatcher) {
                try {
                    val seen = HashSet<ProfileItem>()
                    val duplicates = ArrayList<String>()
                    currentServers().forEach { server ->
                        val profile = server.profile
                        if (!profile.configType.isComplexType()) {
                            val identity = profile.duplicateIdentity()
                            if (!seen.add(identity)) duplicates += server.guid
                        }
                    }
                    // PattNG: what the storage removed, a profile it refused to remove staying.
                    val removed = duplicates.count { removeServer(it) }
                    setupGroupTab(forceRefresh = true)
                    toast(getString(R.string.title_del_duplicate_config_count, removed))
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (e: Exception) {
                    LogUtil.e(AppConfig.TAG, "Delete duplicate failed", e)
                    toastError(R.string.toast_failure)
                }
            }
        }
    }

    private fun removeInvalidServerAsync() {
        launchLoading {
            withContext(ioDispatcher) {
                try {
                    val count = removeInvalidServerInternal()
                    viewModelScope.launch(ioDispatcher) {
                        cacheMutex.withLock { groupDataCache.clear() }
                        setupGroupTab(forceRefresh = true)
                    }
                    toast(getString(R.string.title_del_config_count, count))
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (e: Exception) {
                    LogUtil.e(AppConfig.TAG, "Delete invalid failed", e)
                    toastError(R.string.toast_failure)
                }
            }
        }
    }

    private fun removeInvalidServerInternal(): Int {
        val visibleServersOnly =
            uiState.value.selectedGroupId.isNotEmpty() || uiState.value.searchQuery.isNotBlank()
        return if (visibleServersOnly) {
            currentServers().sumOf { server ->
                removeInvalidServer(server.guid)
            }
        } else {
            removeInvalidServersInGroup("")
        }
    }

    private fun sortByTestResultsAsync() {
        launchLoading {
            withContext(ioDispatcher) {
                try {
                    sortByTestResultsInternal()
                    cacheMutex.withLock { groupDataCache.clear() }
                    setupGroupTab(forceRefresh = true).join()
                    val selectedGroup = uiState.value.selectedGroupId
                    // PattNG: a GroupReading, only looked at here and not shown, see updateGroupUi
                    val firstServer = loadGroup(selectedGroup).servers.firstOrNull()?.guid
                    if (firstServer != null) {
                        val target = LocateTarget(selectedGroup, firstServer)
                        _uiState.update { it.copy(locateTarget = target) }
                    }
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (e: Exception) {
                    LogUtil.e(AppConfig.TAG, "Sort by test results failed", e)
                    toastError(R.string.toast_failure)
                }
            }
        }
    }

    private fun sortByTestResultsInternal() {
        val subs = if (uiState.value.selectedGroupId.isEmpty()) {
            getSubsList()
        } else {
            listOf(uiState.value.selectedGroupId)
        }
        subs.forEach { sortByTestResultsForSub(it) }
    }

    fun subscriptionIdChanged(id: String) {
        if (_uiState.value.groups.none { it.id == id }) return
        mutableServerGroupState(id)
        if (uiState.value.selectedGroupId != id) {
            setSelectedSubscriptionId(id)
            _uiState.update { it.copy(selectedGroupId = id) }
        }
        selectedGroupLoadJob?.cancel()
        selectedGroupLoadJob = viewModelScope.launch(ioDispatcher) {
            try {
                updateGroupUi(id, loadGroup(id))
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                LogUtil.e(AppConfig.TAG, "Failed to load selected group: $id", error)
            }
        }
    }

    /**
     * Reloads the selected group from storage, for a change made to the selection itself (the
     * balancer menu) rather than to the group's contents. Upstream dropped this when the group
     * cache took over; [reloadAllGroups] is not a substitute, it re-reads every group.
     */
    fun reloadServerList() {
        val groupId = uiState.value.selectedGroupId
        selectedGroupLoadJob?.cancel()
        selectedGroupLoadJob = viewModelScope.launch(ioDispatcher) {
            updateGroupUi(groupId, loadGroup(groupId, forceRefresh = true))
        }
    }

    fun reloadAllGroups(groupIds: List<String>) {
        reloadJob?.cancel()
        reloadJob = viewModelScope.launch(preloadDispatcher) {
            val selected = uiState.value.selectedGroupId
            val order = buildList {
                if (selected in groupIds) add(selected)
                addAll(groupIds.filter { it != selected })
            }
            order.forEachIndexed { index, groupId ->
                ensureActive()
                if (index > 0) delay(32)
                updateGroupUi(groupId, loadGroup(groupId, forceRefresh = true))
            }
        }
    }

    fun filterConfig(keyword: String) {
        if (keyword == uiState.value.searchQuery) return
        savedStateHandle[SEARCH_QUERY_KEY] = keyword
        _uiState.update { it.copy(searchQuery = keyword) }
        filterJob?.cancel()
        filterJob = viewModelScope.launch(defaultDispatcher) {
            delay(300)
            // PattNG: with how many of each group's moves were settled when it was cached, and the number of the reading it
            // is, see [updateGroupUi].
            val snapshot = cacheMutex.withLock {
                groupDataCache.mapValues { (groupId, servers) ->
                    GroupReading(servers, settledMoves.getOrDefault(groupId, 0), readingNumbers.getOrDefault(groupId, 0))
                }
            }
            ensureActive()
            snapshot.forEach { (groupId, reading) ->
                ensureActive()
                updateGroupUi(groupId, reading)
            }
        }
    }

    fun updateSelectedGuid(guid: String) {
        setSelectServer(guid)
        _uiState.update { it.copy(selectedGuid = guid) }
    }

    fun refreshSelectedGuid() {
        _uiState.update { it.copy(selectedGuid = getSelectServer()) }
    }

    /**
     * Applies a balancer choice from the connect button's long-press menu for the current
     * subscription: selects (creating on first use) this subscription's policy-group profile
     * with the strategy at [typeIdx] (an index into R.array.policy_group_type), or with
     * [typeIdx] null restores the plain server the balancer profile had replaced.
     * Returns true when the selection changed.
     */
    fun applyBalancer(typeIdx: Int?): Boolean {
        val subId = uiState.value.selectedGroupId
        val currentGuid = uiState.value.selectedGuid
        val current = currentGuid?.let { dataSource.decodeServerConfig(it) }

        if (typeIdx == null) {
            if (current?.configType != EConfigType.POLICYGROUP) return false
            val prev = MmkvManager.decodeSettingsString(AppConfig.PREF_BALANCER_PREV)
                ?.takeIf { g ->
                    dataSource.decodeServerConfig(g)?.let {
                        it.configType != EConfigType.POLICYGROUP
                    } == true
                }
                ?: dataSource.getServerGuidList(subId).firstOrNull { g ->
                    dataSource.decodeServerConfig(g)?.let {
                        it.configType != EConfigType.POLICYGROUP
                    } == true
                } ?: return false
            updateSelectedGuid(prev)
            reloadServerList()
            return true
        }

        // Remember the plain server so "off" can come back to it.
        if (currentGuid != null && current?.configType != EConfigType.POLICYGROUP) {
            MmkvManager.encodeSettings(AppConfig.PREF_BALANCER_PREV, currentGuid)
        }

        val key = AppConfig.PREF_BALANCER_GUID + subId
        val guid = MmkvManager.decodeSettingsString(key)?.takeIf { g ->
            dataSource.decodeServerConfig(g)?.let {
                it.configType == EConfigType.POLICYGROUP && it.policyGroupSubscriptionId == subId
            } == true
        } ?: MmkvManager.encodeServerConfig("", ProfileItem.create(EConfigType.POLICYGROUP).apply {
            val groupName = uiState.value.groups.firstOrNull { it.id == subId }?.remarks.orEmpty()
            remarks = if (groupName.isEmpty()) "Balancer" else "$groupName balancer"
            policyGroupType = typeIdx.toString()
            policyGroupSubscriptionId = subId
            policyGroupTestOutbounds = true
            subscriptionId = subId
        }).also { MmkvManager.encodeSettings(key, it) }

        var changed = false
        val profile = dataSource.decodeServerConfig(guid)
        if (profile != null && profile.policyGroupType != typeIdx.toString()) {
            profile.policyGroupType = typeIdx.toString()
            MmkvManager.encodeServerConfig(guid, profile)
            changed = true
        }
        if (guid != currentGuid) {
            updateSelectedGuid(guid)
            reloadServerList()
            changed = true
        }
        return changed
    }

    fun removeServerAndRefresh(guid: String) {
        if (guid == uiState.value.selectedGuid) {
            toast(R.string.toast_action_not_allowed)
            return
        }
        viewModelScope.launch(ioDispatcher) {
            // PattNG: a removal the storage refused is told; the list, shown anew, keeps the profile.
            if (!removeServer(guid)) toastError(R.string.toast_failure)
            cacheMutex.withLock { groupDataCache.clear() }
            setupGroupTab(forceRefresh = true).join()
        }
    }

    /**
     * Shows the profile [fromGuid] names where the one [toGuid] names stands, and stores it there; the job storing it,
     * null when nothing moved. PattNG: by the two guids, see [storeMove], even when the screen closes right after. A
     * move the storage refused is told, see [MainUiState.moveRefusal], once, when the group's last move asked for is
     * stored, and the groups are shown anew, as stored, so that the reading comes after every move queued behind the
     * refused one. Not in the list of every group, [groupId] empty, which is no stored list.
     */
    fun moveServer(groupId: String, fromGuid: String, toGuid: String): Job? {
        if (groupId.isEmpty()) return null
        synchronized(groupShowLock) {
            val groupState = mutableServerGroupState(groupId).value
            val servers = groupState.servers.toMutableList()
            val fromPosition = servers.indexOfFirst { it.guid == fromGuid }
            val toPosition = servers.indexOfFirst { it.guid == toGuid }
            if (!servers.moveItem(fromPosition, toPosition)) return null
            val rows = groupState.rows.toMutableList()
            rows.moveItem(fromPosition, toPosition)
            mutableServerGroupState(groupId).value = groupState.copy(servers = servers, rows = rows)
            shownMoves.merge(groupId, 1, Int::plus)
            unstoredMoves.merge(groupId, 1, Int::plus)
        }
        // A drag emits several moves; each is stored once the one before it is, in the order they were made.
        val previousPersistenceJob = serverOrderPersistenceJobs[groupId]
        // PattNG: begun at once, on the main thread the move comes on, and the store kept from cancellation, so that a
        // screen closing right after neither stops it nor keeps it from starting.
        return viewModelScope.launch {
            val moved = withContext(NonCancellable + ioDispatcher) {
                previousPersistenceJob?.join()
                storeMove(groupId, fromGuid, toGuid)
            }
            if (!moved) refusedMoveGroups += groupId
            // PattNG: once the group's last move asked for is settled: a refusal among them told, and the groups read anew;
            // or else a reading held back for them taken anew, see [updateGroupUi].
            val (refused, readEarly) = synchronized(groupShowLock) {
                if (unstoredMoves.merge(groupId, -1, Int::plus) != 0) {
                    false to false
                } else {
                    refusedMoveGroups.remove(groupId) to groupsReadEarly.remove(groupId)
                }
            }
            if (refused) {
                val refusal = moveRefusals.incrementAndGet()
                _uiState.update { it.copy(moveRefusal = refusal) }
                setupGroupTab(forceRefresh = true)
            } else if (readEarly) {
                showGroupAnew(groupId)
            }
        }.also { serverOrderPersistenceJobs[groupId] = it }
    }

    /**
     * PattNG: stores the move of the profile [fromGuid] names to where the one [toGuid] names stands, in the list of
     * [groupId] as stored then, see [moveServerInGroup], so that a profile an update stored, or a removal took
     * away, meanwhile is not undone, and makes it in the group's cached list too, under the group's load lock, see
     * [loadGroup]: a reading of the group comes before the move is stored or after it is cached, so the cached list stays
     * the stored one; and counts it settled, see [settledMoves]; then drops the cached list of every group, whose order
     * it changes. Whether the storage took it.
     */
    private suspend fun storeMove(groupId: String, fromGuid: String, toGuid: String): Boolean =
        groupLoadMutexes.computeIfAbsent(groupId) { Mutex() }.withLock {
            val moved = moveServerInGroup(groupId, fromGuid, toGuid)
            cacheMutex.withLock {
                if (moved) {
                    groupDataCache[groupId]?.toMutableList()?.let { cached ->
                        if (cached.moveItem(cached.indexOfFirst { it.guid == fromGuid }, cached.indexOfFirst { it.guid == toGuid })) {
                            groupDataCache[groupId] = cached
                        }
                    }
                }
                // PattNG: settled, stored or refused: a reading from now on has it as stored, see [updateGroupUi].
                settledMoves.merge(groupId, 1, Int::plus)
            }
            moved
        }.also {
            // Let an in-flight All preload finish before invalidating its old order.
            groupLoadMutexes[""]?.withLock {
                cacheMutex.withLock { groupDataCache.remove("") }
            }
        }

    // ---------- Testing ----------
    fun cancelAllPing() {
        bulkTestJob?.cancel()
        bulkTestJob = null
        testRequests.cancelBulk()
        testRequests.invalidateCurrent()
        cancelPendingTestResults()
        resetTestStatus()
        cancelAllPingService()
    }

    private fun resetTestStatus() {
        _uiState.update {
            it.copy(
                isTesting = testRequests.isTesting,
                status = if (testRequests.isTesting) MainStatus.Testing
                else if (it.isRunning) MainStatus.Connected else MainStatus.Disconnected
            )
        }
    }

    fun testAllRealPing(onlyTcp: Boolean = false) {
        cancelAllPing()
        val groupId = uiState.value.selectedGroupId
        val servers = currentServers()
        if (servers.isEmpty()) {
            return
        }
        val serverGuids = servers.map { it.guid }
        mutableServerGroupState(groupId).update { current ->
            current.copy(
                servers = current.servers.map { server ->
                    // The stability fields go with the delay: a row cleared for a re-test that
                    // still shows the old score would claim a verdict the new run has not made
                    // yet, and the list would be sorted by a measurement that no longer exists.
                    if (server.testDelayMillis == 0L) server
                    else server.copy(
                        testDelayMillis = 0L,
                        testJitterMillis = -1L,
                        testLossPercent = -1,
                        testScore = -1,
                    )
                },
                rows = current.rows.map { row ->
                    if (row.testDelayMillis == 0L) row
                    else row.copy(
                        testDelayMillis = 0L,
                        testJitterMillis = -1L,
                        testLossPercent = -1,
                        testScore = -1,
                    )
                }
            )
        }
        val request = testRequests.beginBulk(groupId)
        val message = TestServiceMessage(
            key = AppConfig.MSG_MEASURE_CONFIG_START,
            subscriptionId = groupId,
            serverGuids = if (uiState.value.searchQuery.isNotEmpty()) serverGuids else emptyList(),
            onlyTcp = onlyTcp
        )
        _uiState.update {
            it.copy(
                isTesting = true,
                status = MainStatus.Testing
            )
        }
        bulkTestJob = viewModelScope.launch {
            withContext(ioDispatcher) {
                clearAllTestDelayResults(serverGuids)
                val resetGuids = serverGuids.toHashSet()
                cacheMutex.withLock {
                    groupDataCache[groupId]?.let { cached ->
                        groupDataCache[groupId] = cached.map { server ->
                            if (server.guid !in resetGuids || server.testDelayMillis == 0L) server
                            else server.copy(
                                testDelayMillis = 0L,
                                testJitterMillis = -1L,
                                testLossPercent = -1,
                                testScore = -1,
                            )
                        }
                    }
                }
            }
            sendMsg2TestService(message, request.id)
        }
    }

    private fun cancelPendingTestResults() {
        testResultFlushJob?.cancel()
        testResultFlushJob = null
        pendingTestResults.clear()
    }

    fun testCurrentServerRealPing() {
        if (!uiState.value.isRunning) return
        // The single test runs on the selected server, so that is the row the result belongs to.
        // This is the same store the connection itself is resolved from, so a measurement can
        // never be attributed to a row other than the one that was actually connected.
        val requestId = testRequests.beginCurrent(MmkvManager.getSelectServer())
        _uiState.update { it.copy(isTesting = true, status = MainStatus.Testing) }
        testCurrentServerRealPingService(requestId)
    }

    private fun onTestsFinished(requestId: String, cancelled: Boolean = false) {
        if (testRequests.completeBulk(requestId) == null) return
        // The service may have saved results that the UI hasn't flushed yet.
        if (cancelled) cancelPendingTestResults()
        resetTestStatus()
        viewModelScope.launch(ioDispatcher) {
            cacheMutex.withLock { groupDataCache.clear() }
            reloadAllGroups(_uiState.value.groups.map { it.id })
        }
    }

    fun triggerLocateSelectedServer() {
        viewModelScope.launch(ioDispatcher) {
            val selected = getSelectServer() ?: return@launch
            val profile = decodeServerConfig(selected) ?: return@launch
            val groupId = locateProfileGroupId(profile.subscriptionId, uiState.value.groups) ?: return@launch
            updateGroupUi(groupId, loadGroup(groupId))
            if (_uiState.value.selectedGroupId != groupId) {
                setSelectedSubscriptionId(groupId)
            }
            val target = LocateTarget(groupId, selected)
            _uiState.update {
                it.copy(selectedGroupId = groupId, locateTarget = target)
            }
        }
    }

    private fun consumeLocateTarget(target: LocateTarget) {
        _uiState.update { state ->
            if (state.locateTarget == target) state.copy(locateTarget = null) else state
        }
    }

    // ---------- Running state ----------
    private fun updateRunningState(running: Boolean, clearTestingText: Boolean = true) {
        if (!running || clearTestingText) testRequests.invalidateCurrent()
        _uiState.update { state ->
            state.copy(
                isRunning = running,
                isTesting = testRequests.isTesting,
                status = runningStatus(state.status, state.isRunning, running, clearTestingText)
            )
        }
    }

    override fun onCleared() {
        setupGroupJob?.cancel()
        preloadJob?.cancel()
        selectedGroupLoadJob?.cancel()
        reloadJob?.cancel()
        filterJob?.cancel()
        cancelAllPing()
        serverCountries.close()
        serverFlags.close()
        dataSource.close()
        super.onCleared()
    }

    // ---------- Encapsulated Storage Helpers ----------
    // PattNG: through [dataSource], which a test replaces, see MainViewModelServersChangedTest.
    private fun getSelectedSubscriptionId(): String =
        dataSource.getSelectedSubscriptionId()

    private fun setSelectedSubscriptionId(id: String) {
        dataSource.setSelectedSubscriptionId(id)
    }

    private fun getSelectServer(): String? =
        dataSource.getSelectServer()

    private fun setSelectServer(guid: String) {
        dataSource.setSelectServer(guid)
    }

    private fun getConfirmRemove(): Boolean =
        dataSource.getConfirmRemove()

    private fun getDoubleColumnDisplay(): Boolean =
        dataSource.getDoubleColumnDisplay()

    private fun decodeServerConfig(guid: String): ProfileItem? =
        dataSource.decodeServerConfig(guid)

    private fun decodeAffiliationInfo(guid: String): ServerAffiliationInfo? =
        dataSource.decodeAffiliationInfo(guid)

    private fun decodeSubscription(id: String) =
        dataSource.getSubscriptionItem(id)

    /** PattNG: false when the storage refused it, which leaves the profile as it was. */
    private fun removeServer(guid: String): Boolean =
        dataSource.removeServer(guid)

    private fun removeAllServer(): Int =
        dataSource.removeAllServer()

    private fun removeInvalidServer(guid: String): Int =
        dataSource.removeInvalidServerByGuid(guid)

    /**
     * PattNG: moves the profile [fromGuid] names to where the one [toGuid] names stands in the stored list of [groupId];
     * false when the storage refused it, which leaves the list as it was.
     */
    private fun moveServerInGroup(groupId: String, fromGuid: String, toGuid: String): Boolean =
        dataSource.moveServer(groupId, fromGuid, toGuid)

    private fun clearAllTestDelayResults(guids: List<String>) =
        dataSource.clearAllTestDelayResults(guids)

    private fun getSubsList(): List<String> =
        dataSource.getSubsList()

    private fun initAssets() {
        dataSource.initAssets()
    }

    private fun syncSubscriptions() {
        dataSource.syncSubscriptions()
    }

    private fun getSubscriptions(): List<SubscriptionCache> =
        dataSource.getSubscriptions()

    private fun getServerGuidList(groupId: String): List<String> =
        dataSource.getServerGuidList(groupId)

    private fun removeInvalidServersInGroup(groupId: String): Int =
        dataSource.removeInvalidServersInGroup(groupId)

    private fun sortByTestResultsForSub(subId: String) {
        dataSource.sortByTestResultsForSub(subId)
    }

    private suspend fun importBatchConfigFromText(
        server: String?,
        subscriptionId: String,
        updateUI: Boolean
    ): Pair<Int, Int> = dataSource.importBatchConfig(server, subscriptionId, updateUI)


    private fun shareNonCustomConfigsToClipboard(guids: List<String>): Int =
        dataSource.shareNonCustomConfigsToClipboard(guids)

    private fun share2QRCode(guid: String): Bitmap? =
        dataSource.share2QRCode(guid)

    private fun sendMsg2TestService(msg: TestServiceMessage, requestId: String? = null) {
        dataSource.sendMsg2TestService(msg, requestId)
    }

    private fun cancelAllPingService() {
        dataSource.cancelAllPing()
    }

    /** PattNG: the items of the string array [resId], as the app's language has them. */
    private fun getStringArray(resId: Int): List<String> =
        dataSource.getStringArray(resId)

    /** PattNG: asks the service for its state, see [MainDataSource.queryServiceState]. */
    private fun queryServiceState() {
        dataSource.queryServiceState()
    }

    /** PattNG: a test nobody took is told as cancelled, and as a service that is not running, see MainRepository. */
    private fun testCurrentServerRealPingService(requestId: String) {
        dataSource.testCurrentServerRealPing(requestId)
    }

    // ---------- Factory ----------
    class Factory(private val application: Application) : ViewModelProvider.Factory {
        @Suppress("UNCHECKED_CAST")
        override fun <T : ViewModel> create(modelClass: Class<T>, extras: CreationExtras): T {
            if (modelClass.isAssignableFrom(MainViewModel::class.java)) {
                return MainViewModel(application, extras.createSavedStateHandle()) as T
            }
            throw IllegalArgumentException("Unknown ViewModel class")
        }
    }

    /** PattNG: what becomes of a reading of a group, see [readingFate]. */
    internal enum class ReadingFate { SHOW, OVERTAKEN, HOLD_UNTIL_SETTLED, READ_AGAIN }

    companion object {
        private const val SEARCH_QUERY_KEY = "main_search_query"
        private const val TEST_RESULT_FLUSH_INTERVAL_MS = 500L

        /**
         * PattNG: what becomes of a reading of a group numbered [number] when the one shown last is [lastShown], taken
         * when [settledWhenRead] of the group's moves were settled, now that [shownMoves] were shown and [unsettledMoves]
         * of them are not settled yet, and filtered as the search stands now or not, [filteredAsSearched]: one older than
         * the one shown is not shown over it; one that a move shown since it was taken overtook waits until the group's
         * moves are settled, or, when they are by now, is taken anew, as one filtered for a search changed since is;
         * else it is shown.
         */
        internal fun readingFate(
            number: Int,
            lastShown: Int,
            settledWhenRead: Int,
            shownMoves: Int,
            unsettledMoves: Int,
            filteredAsSearched: Boolean,
        ): ReadingFate =
            when {
                number < lastShown -> ReadingFate.OVERTAKEN
                settledWhenRead < shownMoves && unsettledMoves > 0 -> ReadingFate.HOLD_UNTIL_SETTLED
                settledWhenRead < shownMoves || !filteredAsSearched -> ReadingFate.READ_AGAIN
                else -> ReadingFate.SHOW
            }

        /**
         * The status after a running or stopped signal. A test text survives a repeated signal
         * that changes nothing, but a connecting status does not: the daemon repeats the
         * connecting signal right after a running one whenever the tunnel is still on its way.
         */
        internal fun runningStatus(
            current: MainStatus,
            wasRunning: Boolean,
            running: Boolean,
            clearTestingText: Boolean,
        ): MainStatus =
            if (!clearTestingText && wasRunning == running && current !is MainStatus.Connecting) current
            else if (running) MainStatus.Connected else MainStatus.Disconnected
    }
}
