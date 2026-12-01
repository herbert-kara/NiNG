package com.v2ray.ang.ui.main

import com.v2ray.ang.ui.mobile.main.MainTestRequests
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNotEquals
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class MainTestRequestsTest {
    @Test
    fun onlyTheLatestCurrentRequestCanFinishOnce() {
        val requests = MainTestRequests()
        assertFalse(requests.isTesting)
        assertNull(requests.completeCurrent(""))
        val first = requests.beginCurrent()
        val second = requests.beginCurrent()
        assertNotEquals(first, second)
        assertNull(requests.completeCurrent(first))
        assertTrue(requests.isTesting)
        assertNotNull(requests.completeCurrent(second))
        assertNull(requests.completeCurrent(second))
        assertFalse(requests.isTesting)
    }

    @Test
    fun stopAndRestartInvalidateThePreviousConnectionRequest() {
        val requests = MainTestRequests()
        val stopped = requests.beginCurrent()
        requests.invalidateCurrent()
        assertNull(requests.completeCurrent(stopped))
        val restarted = requests.beginCurrent()
        assertNull(requests.completeCurrent(stopped))
        assertNotNull(requests.completeCurrent(restarted))
    }

    @Test
    fun bulkCancellationAndReplacementRejectLateCompletionEvenInTheSameGroup() {
        val requests = MainTestRequests()
        val cancelled = requests.beginBulk("group")
        requests.cancelBulk()
        assertNull(requests.completeBulk(cancelled.id))
        val replaced = requests.beginBulk("group")
        val current = requests.beginBulk("group")
        assertNull(requests.completeBulk(replaced.id))
        assertEquals(current, requests.bulk)
        assertEquals(current, requests.completeBulk(current.id))
        assertNull(requests.completeBulk(current.id))
        assertFalse(requests.isTesting)
    }

    @Test
    fun currentResultDoesNotFinishAnIndependentBulkTest() {
        val requests = MainTestRequests()
        val bulk = requests.beginBulk("") // All servers is a valid group ID.
        val current = requests.beginCurrent()
        assertNotNull(requests.completeCurrent(current))
        assertTrue(requests.isTesting)
        assertEquals(bulk, requests.completeBulk(bulk.id))
        assertFalse(requests.isTesting)
    }

    // PattNG: the service answers a current request twice, the delay and then the IP lookup.

    @Test
    fun aCurrentRequestTakesItsSecondAnswerButNoOtherRequestsAnswer() {
        val requests = MainTestRequests()
        val older = requests.beginCurrent()
        val current = requests.beginCurrent()
        assertNull(requests.answerCurrent(older))
        assertTrue(requests.isTesting)
        assertNotNull(requests.answerCurrent(current))
        assertFalse(requests.isTesting)
        assertNotNull(requests.answerCurrent(current))
        assertNull(requests.answerCurrent(older))
        assertNull(requests.answerCurrent(""))
        // Its IP lookup cancelled afterwards: not a test that ended unanswered.
        assertNull(requests.completeCurrent(current))
    }

    @Test
    fun aNewTestOrAStopEndsTheAnswersOfTheOldRequest() {
        val requests = MainTestRequests()
        val answered = requests.beginCurrent()
        assertNotNull(requests.answerCurrent(answered))
        val next = requests.beginCurrent()
        assertNull(requests.answerCurrent(answered))
        assertNotNull(requests.answerCurrent(next))
        requests.invalidateCurrent()
        assertNull(requests.answerCurrent(next))
        assertFalse(requests.isTesting)
    }

    /** The fork's country attribution needs the server back from the IP-lookup reply too. */
    @Test
    fun theSecondAnswerCarriesTheServerTheTestRanOn() {
        val requests = MainTestRequests()
        val id = requests.beginCurrent("guid-1")
        assertEquals("guid-1", requests.answerCurrent(id)?.serverGuid)
        assertEquals("guid-1", requests.answerCurrent(id)?.serverGuid)
    }
}
