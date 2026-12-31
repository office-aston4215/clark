package com.aston4215.clark.voice

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import java.nio.FloatBuffer
import java.nio.LongBuffer

/**
 * Silero's window at 16 kHz (32 ms), the context it carries and its default threshold
 * (clients/windows/src/clark/device/vad.py).
 */
const val VAD_WINDOW = 512
const val VAD_CONTEXT = 64
const val VAD_THRESHOLD = 0.5f

/**
 * Silero VAD v6.3 (the `silero_vad.onnx` asset) on the microphone's 16 kHz frames, as the Windows device's `FrameVad`:
 * frames are buffered into 32 ms windows, the model's state and the last 64 samples carry from window to window, and
 * `speech(pcm)` is the newest window's verdict. One thread at a time.
 */
class Vad(model: ByteArray) : AutoCloseable {
    private val env = OrtEnvironment.getEnvironment()
    private val session =
        env.createSession(
            model,
            OrtSession.SessionOptions().apply {
                setInterOpNumThreads(1)
                setIntraOpNumThreads(1)
            },
        )
    private val input = FloatArray(VAD_CONTEXT + VAD_WINDOW) // the context, then the window being filled
    private var filled = 0
    private var state = FloatArray(2 * 128)
    private var last = false

    /** `pcm`: s16le mono at 16 kHz. */
    fun speech(pcm: ByteArray): Boolean {
        for (i in 0 until pcm.size / 2) {
            val sample = (pcm[2 * i].toInt() and 0xff) or (pcm[2 * i + 1].toInt() shl 8)
            input[VAD_CONTEXT + filled++] = sample.toShort() / 32768f
            if (filled == VAD_WINDOW) {
                last = prob() >= VAD_THRESHOLD
                input.copyInto(input, 0, VAD_WINDOW, VAD_CONTEXT + VAD_WINDOW) // the window's end is the next context
                filled = 0
            }
        }
        return last
    }

    /** A new utterance stream (a conversation opened): the model's state, the context and the partial window. */
    fun reset() {
        state = FloatArray(2 * 128)
        input.fill(0f)
        filled = 0
        last = false
    }

    private fun prob(): Float {
        OnnxTensor.createTensor(env, FloatBuffer.wrap(input), longArrayOf(1, input.size.toLong())).use { x ->
            OnnxTensor.createTensor(env, FloatBuffer.wrap(state), longArrayOf(2, 1, 128)).use { s ->
                OnnxTensor.createTensor(env, LongBuffer.wrap(longArrayOf(RATE.toLong())), longArrayOf()).use { sr ->
                    session.run(mapOf("input" to x, "state" to s, "sr" to sr)).use { out ->
                        val next = FloatArray(state.size)
                        (out.get(1) as OnnxTensor).floatBuffer.get(next)
                        state = next
                        return (out.get(0) as OnnxTensor).floatBuffer.get(0)
                    }
                }
            }
        }
    }

    override fun close() = session.close()
}
