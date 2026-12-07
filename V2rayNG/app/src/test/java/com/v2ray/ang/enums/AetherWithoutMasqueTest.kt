package com.v2ray.ang.enums

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

/**
 * PattNG: the one-time move of MASQUE profiles to WireGuard, made when Cloudflare's edge began answering the connect-ip
 * request of aether's MASQUE path with 400 — such a profile never built a tunnel and read as «the core does not
 * connect». The migration in MmkvManager.retireMasqueProtocols reads [AetherProtocol.withoutMasque], so that property is
 * what decides which stored protocols move.
 */
class AetherWithoutMasqueTest {

    /** Every protocol the MASQUE carrier runs comes back as WireGuard, the carrier the edge still answers. */
    @Test
    fun `the protocols the MASQUE carrier runs move to WireGuard`() {
        assertEquals(AetherProtocol.WIREGUARD, AetherProtocol.MASQUE.withoutMasque)
        assertEquals(AetherProtocol.WIREGUARD, AetherProtocol.MIM.withoutMasque)
        assertEquals(AetherProtocol.WIREGUARD, AetherProtocol.WG_OVER_MASQUE.withoutMasque)
    }

    /** The WireGuard carriers keep the choice the user made, so completing the migration never rewrites them twice. */
    @Test
    fun `the WireGuard carriers keep their own choice`() {
        assertEquals(AetherProtocol.WIREGUARD, AetherProtocol.WIREGUARD.withoutMasque)
        assertEquals(AetherProtocol.GOOL, AetherProtocol.GOOL.withoutMasque)
    }
}
