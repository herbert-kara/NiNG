package com.v2ray.ang.enums

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

import com.v2ray.ang.dto.AetherEndpoint

/**
 * PattNG: the one-time repair of the profiles an earlier build moved off MASQUE. That build read Cloudflare's 400 on a
 * MASQUE connect-ip request as the carrier being dead, while the refusal came from the one network it was measured on;
 * MASQUE is answered as usual from a phone or a home line, and it is the carrier that gets through where WireGuard's UDP
 * does not. The repair puts those profiles back on MASQUE, and drops an endpoint pinned on a port WireGuard never
 * answers on from a profile that stays on WireGuard.
 */
class AetherMasqueRepairTest {

    /**
     * A pinned endpoint is dropped only when its port belongs to the MASQUE carrier: Cloudflare answers WireGuard on
     * other ports, and a profile left pinned to 443 fails every attempt with «failed on forced peer».
     */
    @Test
    fun `only the ports the MASQUE carrier answers on count as pinned`() {
        assertEquals(true, AetherEndpoint.pinsMasquePort(443))
        assertEquals(true, AetherEndpoint.pinsMasquePort(8443))
        assertEquals(true, AetherEndpoint.pinsMasquePort(8095))
        assertEquals(true, AetherEndpoint.pinsMasquePort(4443))
        assertEquals(false, AetherEndpoint.pinsMasquePort(2408))
        assertEquals(false, AetherEndpoint.pinsMasquePort(500))
        assertEquals(false, AetherEndpoint.pinsMasquePort(null))
    }

    /** A profile with no protocol of its own reads as WireGuard, which is why the repair asks for MASQUE explicitly. */
    @Test
    fun `a profile without a protocol reads as WireGuard and the repair names MASQUE`() {
        assertEquals(AetherProtocol.WIREGUARD, AetherProtocol.fromString(null))
        assertEquals(AetherProtocol.MASQUE, AetherProtocol.fromString(AetherProtocol.MASQUE.type))
    }
}
