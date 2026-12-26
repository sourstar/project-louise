package org.louise.car

/** What the car shows, and what is pressed there. The guide itself is the app's (src/guide.ts):
 *  the car's service and the app meet here, in one process, on the main thread. */
object Car {
  /** off: no guide is on; held: it is on, and waits. */
  data class Shown(val state: String = "off", val title: String = "", val says: String = "")

  var shown = Shown()
    private set
  /** The app's ear: go, hold, next, more, ask (with its question). Null while the app is not open. */
  var app: ((command: String, question: String) -> Unit)? = null
  /** The car's player, while a car is connected. */
  var player: GuidePlayer? = null

  fun show(now: Shown) {
    shown = now
    player?.changed()
  }

  /** False where nobody is there to do it. */
  fun press(command: String, question: String = ""): Boolean {
    val to = app
    if (to == null || shown.state == "off") return false
    to(command, question)
    return true
  }
}
