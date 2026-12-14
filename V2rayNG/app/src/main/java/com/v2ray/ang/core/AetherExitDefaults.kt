package com.v2ray.ang.core

import com.v2ray.ang.dto.entities.ProfileItem
import com.v2ray.ang.enums.AetherScanMode
import com.v2ray.ang.enums.EConfigType

/**
 * PattNG: what an Aether profile without an exit-node is given so that its tunnel leaves from abroad and its latency
 * test fits the test budget. A MASQUE tunnel dialled straight out of an Iranian line comes out of Cloudflare in Iran,
 * and blocked destinations stall through it, while the same tunnel dialled out through a foreign profile the user
 * already runs leaves abroad; the core's balanced scan also takes about 24 s to validate a gateway, past the latency
 * test's 12 s budget, where the turbo scan validates in about 3 s. The exit-node is the profile the app was last on
 * (SELECTED_SERVER) when it can be one and its name names exactly one profile that can.
 */
object AetherExitDefaults {

    /**
     * The name of the profile an Aether profile with no exit-node dials out through: [selected], when it can be an
     * exit-node (see [AetherExit.takesAsNode]) and its [ProfileItem.remarks] names exactly one such profile of
     * [profiles]; null when there is none, and the profiles are left as they are.
     */
    fun nodeName(profiles: List<ProfileItem>, selected: ProfileItem?): String? {
        if (selected == null || !AetherExit.takesAsNode(selected)) return null
        val name = selected.remarks.trim()
        if (name.isEmpty()) return null
        val named = profiles.count { AetherExit.takesAsNode(it) && it.remarks.trim() == name }
        return if (named == 1) name else null
    }

    /**
     * [profile] with the exit-node [node] where it has none of its own and the turbo scan where its scan mode is blank
     * or the balanced default; null for a profile that needs neither, or for a profile that is not an Aether one. An
     * exit-node the user set and a scan mode that is not the default are kept as they are.
     */
    fun withDefaults(profile: ProfileItem, node: String): ProfileItem? {
        if (profile.configType != EConfigType.AETHER) return null
        val exitNode = profile.aetherExitNode?.takeIf { it.isNotBlank() }
        val scan = profile.aetherScanMode
        val scanMode = scan?.takeIf { it.isNotBlank() && it != AetherScanMode.BALANCED.type }
        if (exitNode != null && scanMode != null) return null
        return profile.copy(
            aetherExitNode = exitNode ?: node,
            aetherScanMode = scanMode ?: AetherScanMode.TURBO.type,
        )
    }
}
