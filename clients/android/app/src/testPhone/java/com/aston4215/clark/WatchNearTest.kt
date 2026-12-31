package com.aston4215.clark

import com.aston4215.clark.voice.CLARK_RINGS
import com.google.android.gms.wearable.CapabilityInfo
import com.google.android.gms.wearable.Node
import org.junit.Assert.assertFalse
import org.junit.Test

class WatchNearTest {
    @Test
    fun anAnswerAfterStopChangesNothing() {
        val watch =
            object : Node {
                override fun getDisplayName() = "Watch"

                override fun getId() = "w"

                override fun isNearby() = true
            }
        WatchNear.onCapabilityChanged(
            object : CapabilityInfo { // the link service does not run
                override fun getName() = CLARK_RINGS

                override fun getNodes() = setOf<Node>(watch)
            }
        )
        assertFalse(WatchNear.rings)
    }
}
