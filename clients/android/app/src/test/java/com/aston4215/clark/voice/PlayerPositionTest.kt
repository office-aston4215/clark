package com.aston4215.clark.voice

import org.junit.Assert.assertEquals
import org.junit.Test

/** The player's positions, driven with track head positions (16 kHz: 16 samples a millisecond). */
class PlayerPositionTest {
    @Test
    fun charsFromWordTimings() {
        val timings = listOf(100 to 2, 250 to 5, 400 to 9) // (ms from the sentence's start, characters heard by then)
        assertEquals(0, heardChars(timings, played = 0, rate = RATE))
        assertEquals(5, heardChars(timings, played = 300L * 16, rate = RATE))
        assertEquals(
            "never less than already heard",
            7,
            heardChars(timings, played = 300L * 16, rate = RATE, heard = 7),
        )

        val positions = Positions()
        positions.add(0, RATE, local = false, samples = 500 * 16, timings = timings)
        positions.wrote(0, 500 * 16)
        assertEquals(listOf(Position(0, 5, false)), positions.advance(head = 300L * 16, queueEmpty = true))
        assertEquals(
            "all played, more may come",
            listOf(Position(0, 9, false)),
            positions.advance(head = 500L * 16, queueEmpty = true),
        )
        positions.complete(0) // from another thread: only marks it; the player thread reports
        assertEquals(
            "complete and all played: done",
            listOf(Position(0, 9, true)),
            positions.advance(head = 500L * 16, queueEmpty = true),
        )
        assertEquals(
            "done is the last report",
            emptyList<Position>(),
            positions.advance(head = 500L * 16, queueEmpty = true),
        )
    }

    @Test
    fun localSentenceDoneWhenDrained() {
        val positions = Positions()
        positions.add(1, RATE, local = true, samples = 3200)
        positions.wrote(1, 3200)
        assertEquals(
            "no timings: no characters",
            listOf(Position(1, 0, false)),
            positions.advance(head = 1600, queueEmpty = false),
        )
        assertEquals(
            "played, but more is queued",
            listOf(Position(1, 0, false)),
            positions.advance(head = 3200, queueEmpty = false),
        )
        assertEquals(
            "played and the player ran dry",
            listOf(Position(1, 0, true)),
            positions.advance(head = 3200, queueEmpty = true),
        )
        positions.add(2, RATE, local = true, samples = 1600)
        positions.add(3, RATE, local = true, samples = 1600)
        positions.wrote(2, 1600)
        positions.wrote(3, 800)
        positions.complete(2) // the next sentence was announced
        assertEquals(
            "not played yet",
            listOf(Position(2, 0, false)),
            positions.advance(head = 4000, queueEmpty = false),
        )
        assertEquals(
            "complete and played",
            listOf(Position(2, 0, true)),
            positions.advance(head = 4800, queueEmpty = false),
        )
    }

    @Test
    fun emptySentenceDoneAtOnce() {
        val positions = Positions()
        positions.add(3, RATE, local = false, samples = 0)
        positions.complete(3)
        assertEquals(
            "no track yet: head 0",
            listOf(Position(3, 0, true)),
            positions.advance(head = 0, queueEmpty = true),
        )
        assertEquals(true, positions.drained(0))
    }
}
