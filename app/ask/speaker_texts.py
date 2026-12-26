"""WHAT THE READER READS when they set up voice recognition
(docs/notes/speechbrain-stt-and-speaker-id.md §3.3 item 3, the guided flow;
operator, 2026-12-10).

CONSENT: per language the Ask page offers (`web.RESULT_LANGUAGES`), at most
three short sentences — what is kept (a voiceprint, not the recordings),
that it stays on this node and never gives access (the token does), that it
can be deleted here. Each text has its own sha256 and every one is accepted
(`speaker.consent_accepted`); the voiceprint keeps the sha256 of the one
shown.

SENTENCES: five per language, one per recording, each about 7–10 s read
aloud at a calm pace; plain everyday words — no names, numbers,
abbreviations or foreign words (each is read differently by different
people), nothing about the reader. Written for Louise, so no rights to clear.
A test holds both tables to every language the page offers
(tests/test_speaker_flow.py).
"""
from __future__ import annotations

CONSENT: dict[str, str] = {
    "en": "Louise keeps a voiceprint of you, a list of numbers made from these recordings; the recordings "
          "themselves are not kept. It stays on this node and never gives access: only your token does. "
          "You can delete it here at any time.",
    "de": "Louise speichert einen Stimmabdruck von Ihnen, eine Zahlenreihe aus diesen Aufnahmen; die Aufnahmen "
          "selbst werden nicht gespeichert. Er bleibt auf diesem Knoten und gewährt nie Zugang: das tut nur Ihr "
          "Token. Sie können ihn hier jederzeit löschen.",
    "fr": "Louise conserve une empreinte de votre voix, une suite de nombres tirée de ces enregistrements ; les "
          "enregistrements eux-mêmes ne sont pas conservés. Elle reste sur ce nœud et ne donne jamais accès à "
          "rien : seul votre jeton le fait. Vous pouvez la supprimer ici à tout moment.",
    "it": "Louise conserva un'impronta della tua voce, una serie di numeri ricavata da queste registrazioni; le "
          "registrazioni non vengono conservate. Resta su questo nodo e non dà mai accesso a nulla: lo fa solo il "
          "tuo token. Puoi cancellarla qui in qualsiasi momento.",
    "es": "Louise guarda una huella de tu voz, una serie de números sacada de estas grabaciones; las grabaciones "
          "no se guardan. Se queda en este nodo y nunca da acceso a nada: eso solo lo hace tu token. Puedes "
          "borrarla aquí en cualquier momento.",
    "pt": "A Louise guarda uma impressão da sua voz, uma série de números tirada destas gravações; as gravações "
          "em si não são guardadas. Ela fica neste nó e nunca dá acesso a nada: só o seu token faz isso. Pode "
          "apagá-la aqui a qualquer momento.",
    "nl": "Louise bewaart een stemafdruk van u, een reeks getallen gemaakt uit deze opnamen; de opnamen zelf "
          "worden niet bewaard. Hij blijft op dit knooppunt en geeft nooit toegang: dat doet alleen uw token. U "
          "kunt hem hier altijd verwijderen.",
    "pl": "Louise przechowuje odcisk Twojego głosu, ciąg liczb utworzony z tych nagrań; samych nagrań nie "
          "przechowuje. Zostaje on na tym węźle i nigdy nie daje dostępu: robi to tylko Twój token. Możesz go tu "
          "usunąć w każdej chwili.",
    "ru": "Louise хранит отпечаток вашего голоса — ряд чисел, полученный из этих записей; сами записи не "
          "хранятся. Он остаётся на этом узле и никогда не даёт доступа: это делает только ваш токен. Вы можете "
          "удалить его здесь в любой момент.",
    "ja": "Louise は、これらの録音から作った数字の並びとしてあなたの声紋を保存し、録音そのものは保存しません。"
          "声紋はこのノードから出ず、アクセス権にもならず、それを決めるのはあなたのトークンだけです。"
          "ここからいつでも削除できます。",
    "zh": "Louise 会保存你的声纹，即由这些录音生成的一串数字，录音本身不会保存。"
          "声纹只留在这个节点上，从不赋予任何访问权限，访问只由你的令牌决定。"
          "你可以随时在这里删除它。",
    "tr": "Louise, bu kayıtlardan elde edilen bir sayı dizisi olan ses izinizi saklar; kayıtların kendisi "
          "saklanmaz. Ses iziniz bu düğümde kalır ve asla erişim vermez: bunu yalnızca jetonunuz yapar. Onu "
          "istediğiniz zaman buradan silebilirsiniz.",
    "fa": "Louise اثر صدای شما را نگه می‌دارد، رشته‌ای از اعداد که از این ضبط‌ها ساخته می‌شود؛ خود ضبط‌ها "
          "نگه داشته نمی‌شوند. این اثر روی همین گره می‌ماند و هرگز دسترسی نمی‌دهد، دسترسی را فقط توکن شما "
          "تعیین می‌کند. هر وقت بخواهید می‌توانید آن را همین‌جا پاک کنید.",
}

#: WHAT A COMPANION READS on somebody else's phone (operator, 2026-12-26, "B"): it is
#: kept by another person's account, so it says whose node, and how it goes away.
COMPANION: dict[str, str] = {
    "en": "Louise keeps a voiceprint of you, a list of numbers made from these recordings, to know when you are "
          "listening; the recordings themselves are not kept. It stays on the node of this phone's owner and never "
          "gives access to anything. You can have it deleted on this phone at any time.",
    "de": "Louise speichert einen Stimmabdruck von Ihnen, eine Zahlenreihe aus diesen Aufnahmen, um zu wissen, wann "
          "Sie zuhören; die Aufnahmen selbst werden nicht gespeichert. Er bleibt auf dem Knoten der Person, der "
          "dieses Telefon gehört, und gewährt nie Zugang. Sie können ihn auf diesem Telefon jederzeit löschen lassen.",
    "fr": "Louise conserve une empreinte de votre voix, une suite de nombres tirée de ces enregistrements, pour savoir "
          "quand vous écoutez ; les enregistrements eux-mêmes ne sont pas conservés. Elle reste sur le nœud du "
          "propriétaire de ce téléphone et ne donne jamais accès à rien. Vous pouvez la faire supprimer sur ce "
          "téléphone à tout moment.",
    "it": "Louise conserva un'impronta della tua voce, una serie di numeri ricavata da queste registrazioni, per sapere "
          "quando stai ascoltando; le registrazioni non vengono conservate. Resta sul nodo del proprietario di questo "
          "telefono e non dà mai accesso a nulla. Puoi farla cancellare su questo telefono in qualsiasi momento.",
    "es": "Louise guarda una huella de tu voz, una serie de números sacada de estas grabaciones, para saber cuándo "
          "estás escuchando; las grabaciones no se guardan. Se queda en el nodo del dueño de este teléfono y nunca da "
          "acceso a nada. Puedes hacer que se borre en este teléfono en cualquier momento.",
    "pt": "A Louise guarda uma impressão da sua voz, uma série de números tirada destas gravações, para saber quando "
          "está a ouvir; as gravações em si não são guardadas. Ela fica no nó do dono deste telefone e nunca dá acesso "
          "a nada. Pode mandar apagá-la neste telefone a qualquer momento.",
    "nl": "Louise bewaart een stemafdruk van u, een reeks getallen gemaakt uit deze opnamen, om te weten wanneer u "
          "luistert; de opnamen zelf worden niet bewaard. Hij blijft op het knooppunt van de eigenaar van deze telefoon "
          "en geeft nooit toegang. U kunt hem op deze telefoon altijd laten verwijderen.",
    "pl": "Louise przechowuje odcisk Twojego głosu, ciąg liczb utworzony z tych nagrań, aby wiedzieć, kiedy słuchasz; "
          "samych nagrań nie przechowuje. Zostaje on na węźle właściciela tego telefonu i nigdy nie daje dostępu do "
          "niczego. Możesz w każdej chwili poprosić o usunięcie go na tym telefonie.",
    "ru": "Louise хранит отпечаток вашего голоса — ряд чисел, полученный из этих записей, — чтобы знать, когда вы "
          "слушаете; сами записи не хранятся. Он остаётся на узле владельца этого телефона и никогда не даёт доступа "
          "ни к чему. Вы можете в любой момент удалить его на этом телефоне.",
    "ja": "Louise は、あなたが聞いていることを知るために、これらの録音から作った数字の並びとしてあなたの声紋を保存し、"
          "録音そのものは保存しません。声紋はこの電話の持ち主のノードから出ず、アクセス権にもなりません。"
          "この電話でいつでも削除してもらえます。",
    "zh": "Louise 会保存你的声纹，即由这些录音生成的一串数字，用来知道你何时在听，录音本身不会保存。"
          "声纹只留在这部手机主人的节点上，从不赋予任何访问权限。"
          "你可以随时在这部手机上让人删除它。",
    "tr": "Louise, ne zaman dinlediğinizi bilmek için bu kayıtlardan elde edilen bir sayı dizisi olan ses izinizi "
          "saklar; kayıtların kendisi saklanmaz. Ses iziniz bu telefonun sahibinin düğümünde kalır ve asla erişim "
          "vermez. Onu istediğiniz zaman bu telefondan sildirebilirsiniz.",
    "fa": "Louise اثر صدای شما را، رشته‌ای از اعداد که از این ضبط‌ها ساخته می‌شود، نگه می‌دارد تا بداند چه وقت گوش "
          "می‌دهید؛ خود ضبط‌ها نگه داشته نمی‌شوند. این اثر روی گره صاحب این تلفن می‌ماند و هرگز به چیزی دسترسی "
          "نمی‌دهد. هر وقت بخواهید می‌توانید بخواهید که روی همین تلفن پاک شود.",
}

SENTENCES: dict[str, tuple[str, ...]] = {
    "en": (
        "On quiet mornings I like to walk along the river, buy warm bread from the bakery and sit for a while in the sun.",
        "My grandmother kept a small notebook of recipes, and every page smelled faintly of cinnamon, lemon peel and strong coffee.",
        "Could you tell me how long the train to the mountains takes, and whether it is better to book a seat in advance?",
        "The library closes early today, so if we hurry we can still borrow the old map of the harbour and the town.",
        "When the storm finally passed, the children ran outside to count the broken branches and look for the brightest rainbow.",
    ),
    "de": (
        "An ruhigen Morgen gehe ich gern am Fluss entlang, kaufe warmes Brot beim Bäcker und sitze eine Weile in der Sonne.",
        "Meine Großmutter hatte ein kleines Heft mit Rezepten, und jede Seite roch ein wenig nach Zimt, Zitronenschale und starkem Kaffee.",
        "Können Sie mir sagen, wie lange der Zug in die Berge braucht und ob man einen Platz besser im Voraus reserviert?",
        "Die Bücherei schließt heute früh, also können wir, wenn wir uns beeilen, noch die alte Karte vom Hafen und der Stadt ausleihen.",
        "Als das Gewitter endlich vorbei war, liefen die Kinder hinaus, zählten die abgebrochenen Äste und suchten den hellsten Regenbogen.",
    ),
    "fr": (
        "Les matins calmes, j'aime me promener le long de la rivière, acheter du pain chaud à la boulangerie et m'asseoir un moment au soleil.",
        "Ma grand-mère gardait un petit carnet de recettes, et chaque page sentait un peu la cannelle, le zeste de citron et le café fort.",
        "Pourriez-vous me dire combien de temps met le train pour la montagne, et s'il vaut mieux réserver une place à l'avance ?",
        "La bibliothèque ferme tôt aujourd'hui, alors si nous nous dépêchons, nous pouvons encore emprunter la vieille carte du port et de la ville.",
        "Quand l'orage est enfin passé, les enfants sont sortis compter les branches cassées et chercher le plus bel arc-en-ciel.",
    ),
    "it": (
        "Nelle mattine tranquille mi piace passeggiare lungo il fiume, comprare il pane caldo dal fornaio e sedermi un po' al sole.",
        "Mia nonna teneva un piccolo quaderno di ricette, e ogni pagina profumava appena di cannella, di scorza di limone e di caffè forte.",
        "Mi sa dire quanto impiega il treno per arrivare in montagna, e se conviene prenotare il posto in anticipo?",
        "La biblioteca oggi chiude presto, quindi se ci sbrighiamo possiamo ancora prendere in prestito la vecchia mappa del porto e della città.",
        "Quando il temporale finalmente passò, i bambini corsero fuori a contare i rami spezzati e a cercare l'arcobaleno più luminoso.",
    ),
    "es": (
        "En las mañanas tranquilas me gusta pasear junto al río, comprar pan caliente en la panadería y sentarme un rato al sol.",
        "Mi abuela guardaba un pequeño cuaderno de recetas, y cada página olía un poco a canela, a piel de limón y a café fuerte.",
        "¿Podría decirme cuánto tarda el tren hasta la montaña y si es mejor reservar el asiento con antelación?",
        "La biblioteca cierra temprano hoy, así que si nos damos prisa todavía podemos pedir prestado el viejo mapa del puerto y de la ciudad.",
        "Cuando por fin pasó la tormenta, los niños salieron a contar las ramas rotas y a buscar el arcoíris más brillante.",
    ),
    "pt": (
        "Nas manhãs tranquilas gosto de caminhar junto ao rio, comprar pão quente na padaria e ficar um pouco sentado ao sol.",
        "A minha avó guardava um pequeno caderno de receitas, e cada página cheirava levemente a canela, a casca de limão e a café forte.",
        "Sabe dizer quanto tempo demora a viagem até às montanhas, e se é melhor reservar um lugar com antecedência?",
        "A biblioteca fecha cedo hoje, por isso, se nos apressarmos, ainda podemos levar emprestado o mapa antigo do porto e da cidade.",
        "Quando a tempestade finalmente passou, as crianças correram lá para fora para contar os ramos partidos e procurar o arco-íris mais brilhante.",
    ),
    "nl": (
        "Op rustige ochtenden wandel ik graag langs de rivier, koop ik warm brood bij de bakker en zit ik even in de zon.",
        "Mijn grootmoeder had een klein schrift met recepten, en elke bladzijde rook een beetje naar kaneel, citroenschil en sterke koffie.",
        "Kunt u mij zeggen hoe lang de trein naar de bergen erover doet, en of ik beter van tevoren een plaats kan reserveren?",
        "De bibliotheek gaat vandaag vroeg dicht, dus als we opschieten kunnen we de oude kaart van de haven en de stad nog lenen.",
        "Toen het onweer eindelijk voorbij was, renden de kinderen naar buiten om de gebroken takken te tellen en de mooiste regenboog te zoeken.",
    ),
    "pl": (
        "W spokojne poranki lubię spacerować wzdłuż rzeki, kupić ciepły chleb w piekarni i posiedzieć chwilę w słońcu.",
        "Moja babcia miała mały zeszyt z przepisami, a każda strona pachniała lekko cynamonem, skórką cytryny i mocną kawą.",
        "Czy może mi pan powiedzieć, jak długo jedzie pociąg w góry i czy lepiej zarezerwować miejsce wcześniej?",
        "Biblioteka zamyka się dziś wcześnie, więc jeśli się pospieszymy, możemy jeszcze wypożyczyć starą mapę portu i miasta.",
        "Kiedy burza wreszcie minęła, dzieci wybiegły na dwór, żeby policzyć połamane gałęzie i poszukać najjaśniejszej tęczy.",
    ),
    "ru": (
        "Тихим утром я люблю гулять вдоль реки, покупать тёплый хлеб в пекарне и немного сидеть на солнце.",
        "Моя бабушка хранила маленькую тетрадь с рецептами, и каждая страница слегка пахла корицей, лимонной цедрой и крепким кофе.",
        "Не подскажете, сколько идёт поезд до гор и лучше ли заранее забронировать место?",
        "Библиотека сегодня закрывается рано, так что если поторопимся, ещё успеем взять старую карту порта и города.",
        "Когда гроза наконец прошла, дети выбежали на улицу считать сломанные ветки и искать самую яркую радугу.",
    ),
    "ja": (
        "静かな朝には、川沿いを散歩して、パン屋で温かいパンを買い、しばらく日なたに座っているのが好きです。",
        "祖母はレシピを書いた小さなノートを持っていて、どのページもシナモンとレモンの皮と濃いコーヒーの香りがしました。",
        "山へ行く電車はどのくらい時間がかかるのか、席は前もって予約したほうがいいのか、教えていただけますか。",
        "図書館は今日は早く閉まるので、急げば港と町の古い地図をまだ借りられるかもしれません。",
        "嵐がようやく過ぎると、子どもたちは外へ走り出て、折れた枝を数え、いちばん明るい虹を探しました。",
    ),
    "zh": (
        "在安静的早晨，我喜欢沿着河边散步，在面包店买一块热面包，然后在阳光下坐一会儿。",
        "我的奶奶有一本小小的菜谱本，每一页都带着淡淡的肉桂、柠檬皮和浓咖啡的香味。",
        "请问坐火车去山里要多长时间，是不是最好提前预订座位呢？",
        "图书馆今天关门很早，如果我们快一点，还来得及借到那张港口和小城的旧地图。",
        "暴风雨终于过去了，孩子们跑到外面，数着被折断的树枝，寻找最明亮的彩虹。",
    ),
    "tr": (
        "Sakin sabahlarda nehir boyunca yürümeyi, fırından sıcak ekmek almayı ve bir süre güneşte oturmayı severim.",
        "Büyükannem küçük bir tarif defteri tutardı ve her sayfası hafifçe tarçın, limon kabuğu ve sert kahve kokardı.",
        "Dağlara giden trenin ne kadar sürdüğünü ve yeri önceden ayırtmanın daha iyi olup olmadığını söyleyebilir misiniz?",
        "Kütüphane bugün erken kapanıyor, acele edersek limanın ve kasabanın eski haritasını hâlâ ödünç alabiliriz.",
        "Fırtına sonunda geçtiğinde çocuklar dışarı koştu, kırılan dalları saydı ve en parlak gökkuşağını aradı.",
    ),
    "fa": (
        "در صبح‌های آرام دوست دارم کنار رودخانه قدم بزنم، از نانوایی نان گرم بخرم و کمی زیر آفتاب بنشینم.",
        "مادربزرگم یک دفترچهٔ کوچک دستور پخت داشت و هر صفحه‌اش کمی بوی دارچین، پوست لیمو و قهوهٔ غلیظ می‌داد.",
        "می‌توانید بگویید قطار تا کوهستان چقدر طول می‌کشد و آیا بهتر است جا را از قبل رزرو کنم؟",
        "کتابخانه امروز زود می‌بندد، پس اگر عجله کنیم هنوز می‌توانیم نقشهٔ قدیمی بندر و شهر را امانت بگیریم.",
        "وقتی طوفان بالاخره گذشت، بچه‌ها بیرون دویدند تا شاخه‌های شکسته را بشمارند و درخشان‌ترین رنگین‌کمان را پیدا کنند.",
    ),
}
