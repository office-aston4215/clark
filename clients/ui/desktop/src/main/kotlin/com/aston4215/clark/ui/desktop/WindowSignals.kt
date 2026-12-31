package com.aston4215.clark.ui.desktop

import java.awt.AWTEvent
import java.awt.Component
import java.awt.Frame
import java.awt.Toolkit
import java.awt.event.AWTEventListener
import java.awt.event.ComponentAdapter
import java.awt.event.ComponentEvent
import java.awt.event.WindowAdapter
import java.awt.event.WindowEvent
import javax.swing.SwingUtilities
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * What the main window tells the app. [onScreen]: visible, not minimized, active, and the owner has pressed a key,
 * clicked or scrolled in it since it last became active. [open]: visible and not minimized, whatever has the focus.
 * [wakes]: a display change, resume from sleep or session unlock ([WindowFrame]).
 */
class WindowSignals(private val window: Frame) {
    private val onScreenFlow = MutableStateFlow(false)
    private val openFlow = MutableStateFlow(false)
    private val wakeFlow = MutableSharedFlow<Unit>(extraBufferCapacity = 1)
    val onScreen: StateFlow<Boolean> = onScreenFlow.asStateFlow()
    val open: StateFlow<Boolean> = openFlow.asStateFlow()
    val wakes: SharedFlow<Unit> = wakeFlow

    private var input = false

    private val inputs = AWTEventListener { e ->
        val source = e.source as? Component ?: return@AWTEventListener
        if (e.id in OWNER_INPUT && (source === window || SwingUtilities.getWindowAncestor(source) === window)) {
            input = true
            update()
        }
    }

    init {
        window.addWindowFocusListener(
            object : WindowAdapter() {
                override fun windowGainedFocus(e: WindowEvent) {
                    input = false
                    update()
                }

                override fun windowLostFocus(e: WindowEvent) {
                    input = false
                    update()
                }
            }
        )
        window.addWindowStateListener { update() }
        window.addComponentListener(
            object : ComponentAdapter() {
                override fun componentShown(e: ComponentEvent) = update()

                override fun componentHidden(e: ComponentEvent) = update()
            }
        )
        window.addWindowListener(
            object : WindowAdapter() {
                override fun windowClosed(e: WindowEvent) {
                    Toolkit.getDefaultToolkit().removeAWTEventListener(inputs)
                    mainActive.value = false
                }
            }
        )
        Toolkit.getDefaultToolkit()
            .addAWTEventListener(
                inputs,
                AWTEvent.KEY_EVENT_MASK or AWTEvent.MOUSE_EVENT_MASK or AWTEvent.MOUSE_WHEEL_EVENT_MASK,
            )
        update()
    }

    fun wake() {
        wakeFlow.tryEmit(Unit)
    }

    private fun update() {
        val shown = window.isVisible && window.extendedState and Frame.ICONIFIED == 0
        openFlow.value = shown
        mainActive.value = shown && window.isActive
        onScreenFlow.value = shown && window.isActive && input
    }

    private companion object {
        val OWNER_INPUT =
            setOf(
                java.awt.event.KeyEvent.KEY_PRESSED,
                java.awt.event.MouseEvent.MOUSE_PRESSED,
                java.awt.event.MouseEvent.MOUSE_WHEEL,
            )
    }
}
