package com.v2ray.ang.core

import com.v2ray.ang.dto.entities.ProfileItem
import com.v2ray.ang.enums.EConfigType
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test

/** Unit tests for AetherExitDefaults: which profile an Aether profile without an exit-node dials out through. */
class AetherExitDefaultsTest {

    private fun profile(
        type: EConfigType,
        remarks: String,
        exitNode: String? = null,
        scanMode: String? = null,
    ) = ProfileItem(configType = type, remarks = remarks, aetherExitNode = exitNode, aetherScanMode = scanMode)

    @Test
    fun aSelectedForeignProfileNamesTheNode() {
        val foreign = profile(EConfigType.VLESS, "Foreign")
        val aether = profile(EConfigType.AETHER, "Aether")
        assertEquals("Foreign", AetherExitDefaults.nodeName(listOf(aether, foreign), foreign))
    }

    @Test
    fun theSelectedProfileItselfCannotBeTheNode() {
        val aether = profile(EConfigType.AETHER, "Aether")
        val foreign = profile(EConfigType.VLESS, "Foreign")
        assertNull(AetherExitDefaults.nodeName(listOf(aether, foreign), aether))
    }

    @Test
    fun aNameTwoProfilesShareNamesNoNode() {
        val foreign = profile(EConfigType.VLESS, "Same")
        val other = profile(EConfigType.TROJAN, "Same")
        val aether = profile(EConfigType.AETHER, "Aether")
        assertNull(AetherExitDefaults.nodeName(listOf(aether, foreign, other), foreign))
    }

    @Test
    fun aBlankNameNamesNoNode() {
        val unnamed = profile(EConfigType.VLESS, "   ")
        val aether = profile(EConfigType.AETHER, "Aether")
        assertNull(AetherExitDefaults.nodeName(listOf(aether, unnamed), unnamed))
    }

    @Test
    fun noSelectedProfileNamesNoNode() {
        val aether = profile(EConfigType.AETHER, "Aether")
        assertNull(AetherExitDefaults.nodeName(listOf(aether), null))
    }

    @Test
    fun withDefaultsGivesAnEmptyProfileTheNodeAndTheTurboScan() {
        val aether = profile(EConfigType.AETHER, "Aether")
        val rewritten = AetherExitDefaults.withDefaults(aether, "Foreign")
        assertEquals("Foreign", rewritten?.aetherExitNode)
        assertEquals("turbo", rewritten?.aetherScanMode)
    }

    @Test
    fun withDefaultsTurnsTheBalancedScanToTurbo() {
        val aether = profile(EConfigType.AETHER, "Aether", exitNode = "Mine", scanMode = "balanced")
        val rewritten = AetherExitDefaults.withDefaults(aether, "Foreign")
        assertEquals("Mine", rewritten?.aetherExitNode)
        assertEquals("turbo", rewritten?.aetherScanMode)
    }

    @Test
    fun withDefaultsKeepsAnExitNodeTheUserSet() {
        val aether = profile(EConfigType.AETHER, "Aether", exitNode = "Mine", scanMode = "thorough")
        assertNull(AetherExitDefaults.withDefaults(aether, "Foreign"))
    }

    @Test
    fun withDefaultsKeepsAScanModeThatIsNotTheDefault() {
        for (mode in listOf("thorough", "verified", "ironclad", "stealth")) {
            val aether = profile(EConfigType.AETHER, "Aether", scanMode = mode)
            val rewritten = AetherExitDefaults.withDefaults(aether, "Foreign")
            assertEquals("Foreign", rewritten?.aetherExitNode, mode)
            assertEquals(mode, rewritten?.aetherScanMode, mode)
        }
    }

    @Test
    fun withDefaultsLeavesANonAetherProfileAlone() {
        val foreign = profile(EConfigType.VLESS, "Foreign")
        assertNull(AetherExitDefaults.withDefaults(foreign, "Foreign"))
    }
}
