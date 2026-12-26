package org.louise.car

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.graphics.Typeface
import android.text.TextPaint
import android.text.TextUtils
import java.io.ByteArrayOutputStream
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.atan2
import kotlin.math.ceil
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.sin

/** THE MAP (src/map.ts says what is on it), drawn as the picture a car shows of what is played: large and few,
 *  for a glance. A car gives a media app no other room. */
object MapPicture {
  /** A session's picture is cut down past 320 dp: this is that on a common phone. */
  const val SIZE = 720
  private const val MIDDLE = SIZE / 2f
  private const val EDGE = SIZE * 0.44f
  /** Names shown at most: what is read while driving. */
  const val NAMES = 5
  /** Of streets, along them; the one the reader is on is written besides. */
  const val ROADS = 5
  private const val INK = 0xFF0E141B.toInt()
  private const val WATER = 0xFF16344A.toInt()
  private const val STREET = 0xFF25313C.toInt()
  private const val MAIN = 0xFF465867.toInt()
  private const val LINE = 0xFF2A3947.toInt()
  private const val IVORY = 0xFFDBE4EA.toInt()
  private const val MUTED = 0xFF7F909D.toInt()
  private const val ROAD = 0xFFA3B2BE.toInt()
  private val BAND = RectF(8f, 8f, SIZE - 8f, 104f)
  private const val WAY = 0xFF2F8F88.toInt()
  private const val ACCENT = 0xFF43BFB4.toInt()

  /** The names written, first to last: what a test can read. */
  var names: List<String> = emptyList()
    private set
  /** And those of streets: along them, and the reader's. */
  var roads: List<String> = emptyList()
    private set
  var here: String? = null
    private set

  fun png(said: String): ByteArray {
    val out = ByteArrayOutputStream()
    val picture = draw(JSONObject(said))
    picture.compress(Bitmap.CompressFormat.PNG, 100, out)
    picture.recycle()
    return out.toByteArray()
  }

  fun distance(m: Int) = if (m < 1000) "$m m" else if (m % 1000 == 0) "${m / 1000} km" else "${m / 1000.0} km"

  private fun Path.add(line: JSONArray) {
    for (i in 0 until line.length() - 1 step 2) {
      val x = MIDDLE + line.getInt(i) / 1000f * EDGE
      val y = MIDDLE + line.getInt(i + 1) / 1000f * EDGE
      if (i == 0) moveTo(x, y) else lineTo(x, y)
    }
  }

  /** The way still to go: over every street and under every mark. */
  private fun lead(c: Canvas, way: JSONArray) {
    val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE; strokeWidth = 13f; color = WAY; strokeCap = Paint.Cap.ROUND; strokeJoin = Paint.Join.ROUND }
    c.save()
    c.clipPath(Path().apply { addCircle(MIDDLE, MIDDLE, EDGE, Path.Direction.CW) })
    c.drawPath(Path().apply { for (i in 0 until way.length()) add(way.getJSONArray(i)) }, paint)
    c.restore()
  }

  /** What to do next, over the top of the map: an arrow the way it goes, how far, and the street's name. */
  private fun turn(c: Canvas, t: JSONObject) {
    c.drawRoundRect(BAND, 24f, 24f, Paint(Paint.ANTI_ALIAS_FLAG).apply { color = WAY })
    val kind = t.getString("kind")
    val line = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE; strokeWidth = 9f; color = INK; strokeCap = Paint.Cap.ROUND; strokeJoin = Paint.Join.ROUND }
    val text = TextPaint(Paint.ANTI_ALIAS_FLAG).apply { color = INK; textSize = 48f; typeface = Typeface.DEFAULT_BOLD }
    val x = 62f
    if (kind == "roundabout") {
      c.drawCircle(x, 56f, 27f, line)
      if (t.has("exit")) c.drawText(t.getInt("exit").toString(), x - text.apply { textSize = 36f }.measureText(t.getInt("exit").toString()) / 2, 69f, text)
    } else {
      // up, and from its middle the way it turns
      val side = if (kind.endsWith("left") || kind == "back") -1 else 1
      val bend = when { kind == "back" -> 180f; kind.startsWith("sharply") -> 135f; kind.startsWith("slightly") -> 45f; kind.startsWith("keep") -> 25f; else -> 90f }
      if (kind == "back") {
        c.drawPath(Path().apply { moveTo(x + 14, 88f); lineTo(x + 14, 44f); arcTo(RectF(x - 14, 28f, x + 14, 60f), 0f, -180f); lineTo(x - 14, 76f) }, line)
        c.drawPath(Path().apply { moveTo(x - 27, 64f); lineTo(x - 14, 78f); lineTo(x - 1, 64f) }, line)
      } else {
        val from = x - side * 14f
        c.drawLine(from, 90f, from, 56f, line)
        c.save()
        c.rotate(side * bend, from, 56f)
        c.drawPath(Path().apply { moveTo(from, 56f); lineTo(from, 22f); moveTo(from - 13, 36f); lineTo(from, 22f); lineTo(from + 13, 36f) }, line)
        c.restore()
      }
    }
    text.textSize = 48f
    val far = t.getString("far")
    c.drawText(far, 124f, 73f, text)
    val at = 124f + text.measureText(far) + 24f
    text.textSize = 36f; text.typeface = Typeface.DEFAULT
    if (t.has("name")) c.drawText(TextUtils.ellipsize(t.getString("name"), text, BAND.right - 20f - at, TextUtils.TruncateAt.END).toString(), at, 70f, text)
  }

  /** The streets and waters, inside the circle: under everything, and quieter than any mark. */
  private fun lay(c: Canvas, ground: JSONObject) {
    fun each(all: JSONArray, does: (JSONArray) -> Unit) = (0 until all.length()).forEach { does(all.getJSONArray(it)) }
    val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply { strokeCap = Paint.Cap.ROUND; strokeJoin = Paint.Join.ROUND }
    c.save()
    c.clipPath(Path().apply { addCircle(MIDDLE, MIDDLE, EDGE, Path.Direction.CW) })
    paint.color = WATER
    // an area at a time: its inner rings are land, and two areas may lie over each other
    each(ground.getJSONArray("water")) { area -> c.drawPath(Path().apply { fillType = Path.FillType.EVEN_ODD; each(area) { add(it) } }, paint) }
    paint.style = Paint.Style.STROKE
    for ((name, wide, ink) in listOf(Triple("rivers", 5f, WATER), Triple("streets", 3f, STREET), Triple("main", 6f, MAIN))) {
      paint.strokeWidth = wide; paint.color = ink
      each(ground.getJSONArray(name)) { line -> c.drawPath(Path().apply { add(line) }, paint) }
    }
    c.restore()
  }

  /** The names of streets, along them and never upside down, on what no mark and no name has taken. */
  private fun write(c: Canvas, ground: JSONObject, taken: MutableList<RectF>): List<String> {
    val all = ground.optJSONArray("roads") ?: return emptyList()
    val written = mutableListOf<String>()
    val text = TextPaint(Paint.ANTI_ALIAS_FLAG).apply { textSize = 25f; textAlign = Paint.Align.CENTER }
    val high = text.textSize
    for (i in 0 until all.length()) {
      if (written.size == ROADS) break
      val name = all.getJSONObject(i).getString("name")
      val a = all.getJSONObject(i).getJSONArray("along").let { p -> FloatArray(4) { k -> MIDDLE + p.getInt(k) / 1000f * EDGE } }
      val long = hypot(a[2] - a[0], a[3] - a[1])
      val wide = text.measureText(name)
      if (long < wide * 0.75f) continue           // a little past its straight stretch is still along it
      val turned = if (a[2] < a[0] || (a[2] == a[0] && a[3] > a[1])) 180f else 0f
      val dx = (a[2] - a[0]) / long
      val dy = (a[3] - a[1]) / long
      // in its middle, or as near to it as is free
      val slack = maxOf(0f, long - wide) / 2
      val spot = listOf(0f, -0.5f, 0.5f, -1f, 1f).firstNotNullOfOrNull { k ->
        val x = (a[0] + a[2]) / 2 + k * slack * dx
        val y = (a[1] + a[3]) / 2 + k * slack * dy
        // a slanted name's own ground: a square at each step along it
        val steps = ceil(wide / high).toInt()
        val own = (0..steps).map { n -> (n / steps.toFloat() - 0.5f) * wide }.map { t -> RectF(x + t * dx - high / 2, y + t * dy - high / 2, x + t * dx + high / 2, y + t * dy + high / 2) }
        if (own.none { b -> taken.any { RectF.intersects(it, b) } }) Triple(x, y, own) else null
      } ?: continue
      c.save()
      c.rotate(Math.toDegrees(atan2(dy, dx).toDouble()).toFloat() + turned, spot.first, spot.second)
      // the street's line does not run through the letters
      text.style = Paint.Style.STROKE; text.strokeWidth = 9f; text.strokeJoin = Paint.Join.ROUND; text.color = INK
      c.drawText(name, spot.first, spot.second + high * 0.35f, text)
      text.style = Paint.Style.FILL; text.color = ROAD
      c.drawText(name, spot.first, spot.second + high * 0.35f, text)
      c.restore()
      taken += spot.third
      written += name
    }
    return written
  }

  private fun draw(d: JSONObject): Bitmap {
    val picture = Bitmap.createBitmap(SIZE, SIZE, Bitmap.Config.ARGB_8888)
    val c = Canvas(picture)
    c.drawColor(INK)
    val line = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE; strokeWidth = 4f; color = LINE }
    val fill = Paint(Paint.ANTI_ALIAS_FLAG)
    val ground = d.optJSONObject("ground")
    if (ground != null) lay(c, ground)
    d.optJSONArray("way")?.let { lead(c, it) }
    c.drawCircle(MIDDLE, MIDDLE, EDGE, line)
    c.drawCircle(MIDDLE, MIDDLE, EDGE / 2, line)
    val taken = mutableListOf<RectF>()
    if (d.has("turn")) taken += BAND                // drawn last, over everything
    val small = TextPaint(Paint.ANTI_ALIAS_FLAG).apply { textSize = 28f; color = MUTED; textAlign = Paint.Align.CENTER }
    fun note(text: String, x: Float, y: Float) {
      val half = small.measureText(text) / 2 + 8
      val box = RectF(x - half, y - 26, x + half, y + 10)
      c.drawRect(box, fill.apply { color = INK })
      c.drawText(text, x, y, small)
      taken += box
    }
    // whose the streets are is said wherever they are shown: their licence asks for it
    val credit = ground?.getString("credit")?.let { "  ·  $it" }.orEmpty()
    note(distance(d.getInt("radius_m")) + credit, MIDDLE, MIDDLE + EDGE + 10)
    val north = Math.toRadians(d.getInt("north").toDouble())
    note("N", MIDDLE + EDGE * sin(north).toFloat(), MIDDLE - EDGE * cos(north).toFloat() + 10)

    // the reader: an arrow where above is the way they go, a dot where it is the north
    fill.color = IVORY
    if (d.getBoolean("ahead")) c.drawPath(Path().apply {
      moveTo(MIDDLE, MIDDLE - 30); lineTo(MIDDLE + 22, MIDDLE + 24); lineTo(MIDDLE, MIDDLE + 12); lineTo(MIDDLE - 22, MIDDLE + 24); close()
    }, fill) else c.drawCircle(MIDDLE, MIDDLE, 16f, fill)
    taken += RectF(MIDDLE - 26, MIDDLE - 32, MIDDLE + 26, MIDDLE + 28)

    val marks = d.getJSONArray("marks").let { all -> (0 until all.length()).map { all.getJSONObject(it) } }
    val spots = marks.map { (MIDDLE + it.getDouble("x").toFloat() * EDGE) to (MIDDLE + it.getDouble("y").toFloat() * EDGE) }
    // the first is the one that matters most: drawn last, on top
    for (i in marks.indices.reversed()) {
      val (x, y) = spots[i]
      val now = marks[i].getString("kind") == "now"
      fill.color = when (marks[i].getString("kind")) { "now" -> ACCENT; "new" -> IVORY; else -> MUTED }
      c.drawCircle(x, y, if (now) 20f else 11f, fill)
      if (now) c.drawCircle(x, y, 32f, line.apply { color = ACCENT })
    }
    // where the reader goes: a flag's worth of its own, named before any place but the one told of
    val goal = d.optJSONObject("goal")
    val end = goal?.let { (MIDDLE + it.getDouble("x").toFloat() * EDGE) to (MIDDLE + it.getDouble("y").toFloat() * EDGE) }?.also { (x, y) ->
      c.drawCircle(x, y, 24f, fill.apply { color = WAY })
      c.drawCircle(x, y, 13f, fill.apply { color = INK })
      c.drawCircle(x, y, 7f, fill.apply { color = IVORY })
      taken += RectF(x - 24, y - 24, x + 24, y + 24)
    }
    // the street the reader is on runs up the picture: its name is written level, where it is read at a glance,
    // over a place's dot
    here = ground?.optString("here")?.ifEmpty { null }?.let { said ->
      val bold = TextPaint(Paint.ANTI_ALIAS_FLAG).apply { textSize = 34f; typeface = Typeface.DEFAULT_BOLD; color = IVORY; textAlign = Paint.Align.CENTER }
      val name = TextUtils.ellipsize(said, bold, 380f, TextUtils.TruncateAt.END).toString()
      val half = bold.measureText(name) / 2 + 18
      val box = RectF(MIDDLE - half, MIDDLE + EDGE - 78, MIDDLE + half, MIDDLE + EDGE - 28)
      c.drawRoundRect(box, 25f, 25f, fill.apply { color = MAIN })
      c.drawText(name, MIDDLE, box.bottom - 13, bold)
      taken += box
      name
    }
    spots.forEach { (x, y) -> taken += RectF(x - 13, y - 13, x + 13, y + 13) }

    val written = mutableListOf<String>()
    val text = TextPaint(Paint.ANTI_ALIAS_FLAG)
    val named = marks.indices.map { Triple(marks[it].getString("name"), marks[it].getString("kind"), spots[it]) }.toMutableList()
    if (goal != null && end != null && goal.getString("name").isNotEmpty()) named.add(named.count { it.second == "now" }, Triple(goal.getString("name"), "goal", end))
    for ((said, kind, spot) in named) {
      if (written.size == NAMES) break
      val now = kind == "now"
      text.textSize = if (now) 42f else 32f
      text.color = when (kind) { "now" -> ACCENT; "new", "goal" -> IVORY; else -> MUTED }
      text.typeface = if (now || kind == "goal") Typeface.DEFAULT_BOLD else Typeface.DEFAULT
      val name = TextUtils.ellipsize(said, text, if (now) 440f else 280f, TextUtils.TruncateAt.END).toString()
      val wide = text.measureText(name)
      val high = text.textSize
      val gap = if (now) 38f else if (kind == "goal") 30f else 18f
      val (x, y) = spot
      // under it, over it, to the right, to the left: the first that is free; the one told of is written all the same
      val places = listOf(x - wide / 2 to y + gap, x - wide / 2 to y - gap - high, x + gap to y - high / 2, x - gap - wide to y - high / 2)
        .map { (l, t) -> l.coerceIn(8f, SIZE - 8 - wide).let { left -> RectF(left, t, left + wide, t + high) } }
      val at = places.firstOrNull { b -> b.top > 4 && b.bottom < SIZE - 4 && taken.none { RectF.intersects(it, b) } } ?: if (now) places[if (y > MIDDLE) 1 else 0] else continue
      // an edge of the ground's own colour: a name over the way is read all the same
      c.drawText(name, at.left, at.bottom - high * 0.2f, Paint(text).apply { style = Paint.Style.STROKE; strokeWidth = 9f; strokeJoin = Paint.Join.ROUND; color = INK })
      c.drawText(name, at.left, at.bottom - high * 0.2f, text)
      taken += at
      written += name
    }
    names = written
    d.optJSONObject("turn")?.let { turn(c, it) }
    // last: a place's name comes before a street's
    roads = if (ground != null) write(c, ground, taken) else emptyList()
    return picture
  }
}
