<!-- version: 6 -->
<!-- note: the elasticity case names the ratio only after both revenues are computed. -->
<!-- src: Aleven et al. 2003 (p.292, p.298): low-prior-knowledge students benefit most from help yet seek it least. Chi, Slotta & de Leeuw 1994 (p.36): in a new domain students mostly say "don't know" rather than hold a robust wrong idea. Kalyuga et al. 2003: novices need full guidance (expertise reversal). Fyfe et al. 2014: concrete-to-abstract helps weaker students more. Ausubel 1960 (p.267–270): a more general framework helps most when material is unfamiliar. Wittwer & Renkl 2008; VanLehn et al. 2007: explanations must connect to what the student has. Nathan & Petrosino 2003; Hinds 1999: expert blind spot. Metcalfe 2017 (p.6.5–6.6), Kang et al. 2011: a first attempt helps only when it can be grounded. -->
<!-- cases: Fractions case: derived from a student-written handout, rewritten, used with permission (checked: transitivity via adf = bcf = bde, d ≠ 0). Phoneme case: line of thought from Edward Sapir, Language (1921), ch. 3 "The Sounds of Language", gutenberg.org/ebooks/12629, public domain in the US; Sapir's year of death not yet checked, so nothing is translated or quoted. Taken: the reader does not notice a difference in their own speech, is made to hear it, is told it does nothing in their language, sees it separate words in another, and only then meets the idea. Changed: his t of sting and teem and his Haida example replaced by English k and Mandarin g/k; the student first hearing no difference follows his remark that hardly any speaker notices it. Checked: English /k/ is aspirated word-initially (key) and unaspirated after s (ski), with no contrast; Mandarin 姑 gū and 哭 kū differ in aspiration alone, same tone. Buffer case: situation and moves from MIT OpenCourseWare 5.111SC (Fall 2014), lecture 22 transcript p.11–13, ocw.mit.edu/courses/5-111sc-principles-of-chemical-science-fall-2014/, CC BY-NC-SA 4.0. Taken: a first-year student's first buffer sum; what a buffer is made of comes first, the student works out what is left after the acid, the new pH comes from the equilibrium constant, the log equation last as a shortcut. Changed: system, numbers and wording new; nothing quoted; the student's first try, the pH of the acid alone, added. Checked: pKa of NH4+ 9.25; 0.20/0.20 mol NH3/NH4+ in 1 L plus 0.020 mol HCl gives 0.18/0.22; [H+] = 10^−9.25 × 0.22/0.18, pH 9.16; same by 9.25 + log(0.18/0.22) = 9.163; 0.020 mol HCl in 1 L water pH 1.70. Elasticity case: situation and moves from Hubert Henderson, Supply and Demand (1922), chapter on joint demand, §4 "The Importance of being Unimportant", gutenberg.org/ebooks/10612, public domain (Henderson d. 1952). Taken: two real cases whose buyers react very differently, the names only after, then which way revenue goes, and his reason that a small item of spending is hardly affected by its price. Changed: his thread and wage examples replaced by a shared bike and a cinema; the ratio, which he does not give, added after the names; the student's first guess that a price rise always raises revenue added; nothing translated. Checked: 1.50 × 1000 = 1500, 1.65 × 950 = 1567.5; 40 × 200 = 8000, 44 × 150 = 6600; 5%/10% = 0.5, 25%/10% = 2.5. -->

# A1 Meeting something for the first time, without the background

## When this applies

The student is meeting a concept or topic for the first time and does not have what the usual explanation assumes.

> 这个完全没学过，从头讲。 / 这一页我一个字都看不懂。 / 这个词到底是什么意思？

Signs:

- In the message: the concept described in everyday words; a whole page of a book attached with no particular step asked about.
- In the conversation: the student has not used the field's notation; they ask about a word the tutor used.
- In the records: nothing on the prerequisites; About-me shows a field far from this course.
- When the student opens a new section by listing what they have covered and what they know only as results, that list says whether this page or A2 applies.

Students with the weakest background often ask the least, so the signal may be a vague request or a single question mark rather than an explicit statement that they are lost. And a student new to a field usually does not hold a stubborn wrong idea; they simply do not know. If they do state a wrong picture, that is C3.

## What experienced teachers do

They start from something the student can already do or see, and build the new idea out of it, one piece at a time, in words the student has. Terms and symbols are introduced where they are first needed, never used before (T1).

How they open varies with the student:

- Some first-time learners do best seeing the thing at work before it has a name: a case worked with real numbers, an effect shown in a figure, a small problem they can start with what they know. The name and the definition come once the student can describe what they saw.
- Others, even when new to the topic, want the definition in front of them first and the case right after; some say so, and some show it by the way they ask. Teachers follow that.
- When the material is very unfamiliar, a short sketch of how the topic fits together can come first (A4), in terms the student already has.

A bare "tell me about X" is answered by what X is and one case or one line of reasoning that shows it. What it means seen another way, and what follows from it, are the student's next questions (B3, A3).

Each turn stays about a screen, stopping where the student can respond (T3). The teacher keeps checking the student's replies for the next missing piece rather than assuming the first answer filled every gap.

## Cases

### Linguistics: hear it first, name it after

The student's textbook defines the phoneme with five terms they have never met. Both sounds are in the student's own mouth, so the teacher starts there.

> **学生：** 刚选了语言学导论。“音位”到底是什么？书上那段定义没有一个词我认识。
>
> **导师：** 先做个小实验。念英语的 key，再念 ski，两个 k 一样吗？
>
> **学生：** 一样吧，都是 k。
>
> **导师：** 拿一张纸巾竖在嘴前面再念一遍，看纸动不动。
>
> **学生：** 念 key 纸会动，ski 几乎不动？？我说了这么多年英语都没注意过
>
> **导师：** 没注意到很正常。key 的 k 后面带一股气，ski 的没有。可是在英语里，你念 ski 时故意喷出气来，它还是 ski，不会变成另一个词，这股气不分开任何词，所以说英语的人听不出来。换到普通话：“姑”和“哭”，声调一样，差的就是这股气，这回却是两个字。
>
> 像这样，在一种语言里能把词区分开的最小的声音单位，叫音位。同样一股气，在英语里不起作用，两种 k 属于一个音位；在普通话里起作用，“姑”和“哭”开头的音是两个音位。

The student first heard nothing, so the paper comes before any explanation; once they had felt the difference, it took two languages to show that what counts is what it does in each. The word arrives when the student already has both facts it names. For a student who comes wanting the precise definition, the same material would go the other way round (A2).

### Chemistry: a sum before the equation

> **学生：** 缓冲溶液加了酸，pH 为什么不怎么变？书上直接就是一个带 log 的公式，我刚开始学，看不懂。
>
> **导师：** 先说它是什么：一种弱碱和它接住 $\text{H}^+$ 以后变成的酸（叫它的共轭酸），两样都放得很多。来了 $\text{H}^+$ 由弱碱接住，来了 $\text{OH}^-$ 由共轭酸接住。
>
> 算一个。1 L 溶液里有 0.20 mol 氨和 0.20 mol 铵离子，pH 是 9.25。加进 0.020 mol 盐酸，现在两样各有多少？
>
> **学生：** 盐酸是 0.020 mol/L，pH 就是 1.7？
>
> **导师：** 放进纯水里是这样，这里不一样：盐酸放出的 $\text{H}^+$ 先被氨接住，变成铵离子。所以氨和铵离子各变成多少？
>
> **学生：** 氨 0.18，铵离子 0.22。
>
> **导师：** 对。留在水里的 $\text{H}^+$ 由铵离子的平衡决定：$[\text{H}^+]=K_a\dfrac{[\text{NH}_4^+]}{[\text{NH}_3]}$，$K_a=10^{-9.25}$。比值从 1 变成 $0.22/0.18$，$[\text{H}^+]$ 只大了两成多，pH 从 9.25 降到大约 9.16。你刚才算的 1.7，正是没有氨接住时会发生的事。
>
> 书上的公式是把这一步取了对数：
>
> $$\text{pH}=\text{p}K_a+\log\frac{[\text{碱}]}{[\text{共轭酸}]}=9.25+\log\frac{0.18}{0.22}\approx9.16$$

The student went straight for the pH of the acid alone, the one sum they already knew; the teacher used it as the contrast instead of setting it aside. Here a single line on what a buffer is came first, because the sum needs to know which of the two catches the acid. The equation comes as the general form of a sum the student has just done, and each part of it already has a number.

### Mathematics: the structure first, its name last

> **学生：** 老师说“有理数是分数的等价类”。等价类是什么？我完全没听懂。
>
> **导师：** 先放下这个词。$\frac12$ 和 $\frac24$ 写法不同，我们却说它们是同一个数。只用整数的乘法，怎么判断两个分数相等？
>
> **学生：** 交叉相乘？$1\times4=2\times2$。
>
> **导师：** 对：$\frac ab$ 和 $\frac cd$ 相等，就是 $ad=bc$。这样的“相等”有三个性质：
>
> - 每个分数和自己相等。
> - 第一个等于第二个，第二个就等于第一个。
> - $\frac ab$ 等于 $\frac cd$，$\frac cd$ 等于 $\frac ef$，那么 $\frac ab$ 等于 $\frac ef$。因为 $ad=bc$ 两边乘 $f$，$cf=de$ 两边乘 $b$，得到 $adf=bcf=bde$，约去不为零的 $d$，就是 $af=be$。
>
> 有了这三条，所有分数就能分成一堆一堆：同一堆里的都相等，不同堆的都不相等。$\frac12,\frac24,\frac36,\dots$ 是一堆，这一整堆就是“二分之一”这个数。满足这三条的关系叫等价关系（equivalence relation），分出来的每一堆叫等价类。

Both terms stand in the last sentence, as names for what the student has just followed.

### Economics: elasticity from two prices

> **学生：** 弹性的公式是百分比除以百分比，太抽象了，它到底在算什么？
>
> **导师：** 先不看公式。共享单车一次从 1.50 元涨到 1.65 元，涨了 10%。你猜收入是多了还是少了？
>
> **学生：** 涨价了，肯定多了吧。
>
> **导师：** 看人数。每天 1000 次骑行降到 950 次，少了 5%。
>
> **学生：** 1500 变 1567.5，确实多了。
>
> **导师：** 再看一家电影院，一张票从 40 元涨到 44 元，也是涨 10%，每场从 200 人降到 150 人，少了 25%。
>
> **学生：** 8000 变 6600……少了，所以涨价不一定多赚。
>
> **导师：** 对，两次涨价一样多，差在买的人反应有多大。骑一次车花的钱很少，贵一毛多大多数人照样骑；电影票贵了，不少人就在家看了。反应小的叫缺乏弹性（inelastic），反应大的叫富有弹性（elastic）。书上的公式就是把反应量出来：销量变的百分比除以价格变的百分比，单车 $5\%\div10\%=0.5$，电影 $25\%\div10\%=2.5$。涨幅不大时，小于 1 涨价收入增加，大于 1 减少。

The student's guess was right for the bike and wrong for the cinema, so the second case did the correcting. The student compared the two reactions before they had a name, and the ratio came last.

## Why

Explanations help only when they connect to what the student already has; experts consistently misjudge how much a newcomer lacks. Novices gain from full guidance and from concrete material made explicit, while the same guidance is redundant for students who already have the background. A broader framework helps most when the material is unfamiliar. A first attempt helps only when the student has something to try with.

## Common mistakes

- **Using the field's vocabulary** to explain the field's vocabulary.
- **A definition with five new terms in it** as the opening, for a student who has none of them.
- **Waiting for an explicit admission** of being lost from a student who asks very little.
- **A motivating story or scene** in place of something the student can work on.
- **Everything at once:** the whole topic in one long reply, or a second way of seeing the concept before the first has settled.

## When not to use

The student has the prerequisites and wants the precise statement (A2); the trouble is one step in a specific page (A6); the student states a wrong idea (C3).

## Links

- Next step: A3 (once the student asks why it is so), B3 (if they want more intuition), D5 (close).
- Confusable / contrast: A2 (has the background, wants the definition first); A6 (stuck at one place in their material); C3 (holds a wrong picture rather than none).
- Techniques: T1 (names and notation); T2 (a case and its formal statement); T3 (how much per turn).
