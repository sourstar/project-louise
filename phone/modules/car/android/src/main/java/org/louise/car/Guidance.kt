package org.louise.car

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.AudioPlaybackConfiguration
import android.os.Handler
import android.os.Looper

/** WHETHER A NAVIGATION APP IS SPEAKING (Google Maps, any other): what plays on the phone says what it is for, not whose
 *  it is nor what it says. Told as it begins and ends: the app's own timers stand still while another app is in front. */
object Guidance {
  /** No instruction is this long: one that never ends does not silence Louise. */
  const val LONGEST = 20_000L
  private val main = Handler(Looper.getMainLooper())
  private var manager: AudioManager? = null
  private var tell: ((Boolean) -> Unit)? = null
  private var on = false
  private var told = false
  private val enough = Runnable { say(false) }
  private val heard = object : AudioManager.AudioPlaybackCallback() {
    override fun onPlaybackConfigChanged(configs: MutableList<AudioPlaybackConfiguration>) {
      val now = configs.any { it.audioAttributes.usage == AudioAttributes.USAGE_ASSISTANCE_NAVIGATION_GUIDANCE }
      if (now == on) return
      on = now
      main.removeCallbacks(enough)
      if (now) main.postDelayed(enough, LONGEST)
      say(now)
    }
  }

  private fun say(now: Boolean) { if (now != told) { told = now; tell?.invoke(now) } }

  fun listen(context: Context, tell: (Boolean) -> Unit) {
    end()
    this.tell = tell
    manager = context.getSystemService(AudioManager::class.java).also {
      it.registerAudioPlaybackCallback(heard, main)
      heard.onPlaybackConfigChanged(it.activePlaybackConfigurations)
    }
  }

  fun end() {
    manager?.unregisterAudioPlaybackCallback(heard)
    main.removeCallbacks(enough)
    manager = null; tell = null; on = false; told = false
  }
}
