package com.aston4215.clark.ui

import java.security.KeyFactory
import java.security.SecureRandom
import java.security.spec.PKCS8EncodedKeySpec
import java.security.spec.X509EncodedKeySpec
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.KeyAgreement
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * Sealed values (shared/src/clark/protocol/seal.py): base64 of `ephemeral public key | nonce | AES-256-GCM`, the key
 * HKDF-SHA256 of the X25519 secret with info `INFO | ephemeral | recipient`. Keys are raw 32-byte X25519 keys.
 */
object Seal {
    private val INFO = "clark ui seal v1".encodeToByteArray()
    private val BASE = ByteArray(32).also { it[0] = 9 } // the X25519 base point: secret(private, BASE) = public
    // The DER that RFC 8410 puts before a raw X25519 key. Encoded, since Android's Conscrypt refuses the XEC*KeySpecs.
    private val PKCS8 = "302e020100300506032b656e04220420".hexToByteArray()
    private val X509 = "302a300506032b656e032100".hexToByteArray()
    private val random = SecureRandom()
    private val b64 = Base64.getEncoder()
    private val unb64 = Base64.getDecoder()

    private fun x25519(private: ByteArray, public: ByteArray): ByteArray {
        val factory = KeyFactory.getInstance("XDH")
        val priv = factory.generatePrivate(PKCS8EncodedKeySpec(PKCS8 + private))
        val pub = factory.generatePublic(X509EncodedKeySpec(X509 + public))
        return KeyAgreement.getInstance("XDH")
            .apply {
                init(priv)
                doPhase(pub, true)
            }
            .generateSecret()
    }

    fun publicOf(private: ByteArray): ByteArray = x25519(private, BASE)

    /** A fresh key pair: (private, base64 public). The public key goes in a sealed read's args. */
    fun newKey(): Pair<ByteArray, String> {
        val private = ByteArray(32).also(random::nextBytes)
        return private to b64.encodeToString(publicOf(private))
    }

    private fun hmac(key: ByteArray, data: ByteArray): ByteArray =
        Mac.getInstance("HmacSHA256").apply { init(SecretKeySpec(key, "HmacSHA256")) }.doFinal(data)

    private fun aesKey(shared: ByteArray, ephemeral: ByteArray, recipient: ByteArray): ByteArray {
        val prk = hmac(ByteArray(32), shared) // HKDF extract, no salt
        return hmac(prk, INFO + ephemeral + recipient + byteArrayOf(1)).copyOf(32) // HKDF expand, one block
    }

    private fun gcm(mode: Int, key: ByteArray, nonce: ByteArray, data: ByteArray): ByteArray =
        Cipher.getInstance("AES/GCM/NoPadding")
            .apply { init(mode, SecretKeySpec(key, "AES"), GCMParameterSpec(128, nonce)) }
            .doFinal(data)

    /** `text` sealed to `recipient` (base64). `ephemeral` and `nonce` are for the test vectors only. */
    fun seal(recipient: String, text: String, ephemeral: ByteArray? = null, nonce: ByteArray? = null): String {
        val to = unb64.decode(recipient)
        val eph = ephemeral ?: ByteArray(32).also(random::nextBytes)
        val ephPublic = publicOf(eph)
        val iv = nonce ?: ByteArray(12).also(random::nextBytes)
        val body = gcm(Cipher.ENCRYPT_MODE, aesKey(x25519(eph, to), ephPublic, to), iv, text.encodeToByteArray())
        return b64.encodeToString(ephPublic + iv + body)
    }

    /** A value sealed to `private`'s public key; throws when it is not one. */
    fun unseal(private: ByteArray, sealed: String): String {
        val raw = unb64.decode(sealed)
        val eph = raw.copyOfRange(0, 32)
        val key = aesKey(x25519(private, eph), eph, publicOf(private))
        return gcm(Cipher.DECRYPT_MODE, key, raw.copyOfRange(32, 44), raw.copyOfRange(44, raw.size)).decodeToString()
    }
}
