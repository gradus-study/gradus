<!-- version: 4 -->
<!-- Technique page, opened only through links from situation pages and planner core; read-only for the planner; returned by open_page("T5"). -->
<!-- why scaffolding has conditions: insight is a reorganisation of what the student already holds, by connecting (recognising an instance of a structure they have) or taking apart (seeing which conditions carry the weight), so a step toward a structure they do not have has nothing to work on. The evidence is a new use the student makes that checks out; an aha feeling or a restatement is not evidence. Whether the structure is theirs is judged from their first step or a discriminating question, never "do you understand?". -->
<!-- why it hands over to T4: when the connection is to another representation or a same-form system, the step sets the two side by side and the student recognises it; T4 then checks it and adds the conditions and where it stops. -->
<!-- why when to stop stepping and tell is described by the student's state, not by a number of misses: the same count means different things for different students. -->
<!-- src (literature): VanLehn et al. 2003 (p.220, p.240, p.243–245): impasses (stuck, error, correct but uncertain) precede most learning; let the student try; explain after they have tried and failed. Moss, Kotovsky & Cagan 2011 (p.140, p.145): a hint helps most at the impasse; past it, fixation grows. Wood & Middleton 1975 (p.188); Wood & Wood 1999 (p.154, p.167): contingent help, one level more after failure, less after success; a student who needs only the merest hint is at a different level. Schwartz & Bransford 1998 (p.475, p.477): telling works once the student has noticed the distinction; without readiness it is memorised. Kalyuga 2003 (p.27); Razzaq & Heffernan 2009: less guidance for stronger students. Kalyuga & Sweller 2005 (p.85): the first step shows which knowledge the student is using. Graesser, Person & Magliano 1995 (p.509–510): comprehension checks are unreliable; ask a discriminating question. Kizilirmak et al. 2015 (PDF p.9, perceptual task): self-generated solutions recognised a week later 78% vs 41% for solutions seen. Danek & Wiley 2017 (p.7): 37% of wrong solutions carried high aha ratings. Kapur 2016 (p.5): when the student's own resources run out, teach, building on their attempt. -->
<!-- cases: written for this page; synthetic, no transcript text. Checked: install order: util→web, util→db, web→app, db→app is a diamond; a directed graph has an order exactly when it has no cycle; web and db can be installed together because no path joins them, and with db→cache→web one does although no direct arrow does; ordering takes time linear in packages plus arrows, three-colouring is NP-complete. Escape speed: gravity is radial, so dW = -(GMm/r²) dr on any path and W = GMm(1/r - 1/R); sqrt(2·3.986e14/6.371e6) = 11.2 km/s, Moon sqrt(2·4.9e12/1.74e6) = 2.4 km/s; at zero energy the orbit is a parabola, above it a hyperbola, each with one closest point, so a launch with an outward component moves away for good; air drag depends on the path. Biochemistry: an enzyme raises forward and reverse rates by the same factor, K unchanged; hexokinase, PFK-1, pyruvate kinase are far from equilibrium in cells, the other seven glycolytic steps near it; bypasses: glucose-6-phosphatase, fructose-1,6-bisphosphatase, pyruvate carboxylase + PEPCK; running PFK-1 and FBPase together hydrolyses ATP for nothing; glycogen synthesis goes through UDP-glucose (UTP spent), breakdown by phosphorolysis, glycogen synthase and phosphorylase regulated reciprocally. -->

# T5 Scaffolding toward insight

Technique page. Situation pages link here: A3, C1, C2, D2, when the student holds the structure that would answer their question. How to put down one or two steps so the student makes the connection themselves, and when not to.

## What it is for

Sometimes the student has everything needed and lacks only a reorganisation: seeing that the thing in front of them is an instance of a structure they hold, so its properties come for free (connecting), or seeing which conditions in an argument carry the weight and which are artefacts of the proof (taking apart). Told "this is just a directed graph", the student has a sentence; seeing it themselves, they can use directed graphs on the new thing, and remember it far better.

The evidence is what the student does next: a use they make on their own (a second instance, a generalisation, a shortcut), which the tutor checks. "原来如此" or "妙啊" is a cue to look, not evidence; students feel it about wrong conclusions too.

## When it applies

All three hold:

- **The student is at a point:** stuck at one place in their own attempt, asking why a step holds, or remarking on a coincidence. Not in the middle of a smooth stretch, and never as a set-up the tutor arranges unasked.
- **The structure is already theirs,** judged from what they have written, their learning records, or one question whose answer differs depending on whether they have it. "懂了吗" and "学过吗" are not evidence.
- **They have not asked to be told,** are not racing an exam, and have not been going round this point for several turns. Then tell (B1, D2).

When the structure is not theirs, a step has nothing to grip: explain instead, using the student's attempt as the contrast, what their guess got right and what it lacked. When they are only curious about a connection that needs something they have not learned, say in one sentence what it needs and where they would meet it.

## What experienced teachers do

The first step is the smallest thing that puts the material next to the structure: the smallest instance written out, one line of the student's own working taken slower, a list of what we have and what we assume. It does not name the structure.

After a miss, the next step is more specific, not a rewording: an operation they can do right now ("draw each pair as an arrow from the one installed first", "split the small displacement along the radius and across it"), never a second question at the same level. After a catch, the teacher steps back to a one-line confirmation. When the student sees the difference but cannot name it, or has tried and still does not see it, the teacher names it. When a concrete operation has missed too and nothing more specific is left short of the answer, the teacher explains directly, with the reason.

When the connection is to another representation the student has learned, or to a system they know that obeys a relation of the same form, the step sets the two side by side and leaves the recognising to them; once they see it, T4 is for checking it and adding what recognition leaves out, the conditions and where the two part.

A strong student often needs only a verdict and the one gap; a student with less behind them needs the concrete step sooner. If the student says "直接告诉我", the teacher tells, and may end by asking for one sentence on why it holds, without pressing. When the student makes a new use, the teacher checks it; if it is half right, the teacher says which half (C1).

## Cases

### Programming: install order as a graph (connecting)

A student is writing a script that installs a batch of packages, each listing the packages it needs. Their records show a graph theory course, met as maps and shortest paths.

> **学生：** 我现在是一遍遍扫整个列表，哪个包要的东西都装好了就装它，扫到一轮什么都没装为止。能跑，就是感觉很土。这种事有没有正经的想法？

The answer is probably theirs. One question checks whether they hold direction on edges, not whether they remember the course:

> **导师：** 先不说装包。地图上有单行道，你们图论里怎么画？从 A 能走到 B，能不能推出从 B 能走回 A？
>
> **学生：** 边带方向，画成箭头，有向图。推不出，单行道就回不来。

Directed graphs are in hand. The first step is the smallest instance, without the words "directed graph":

> **导师：** 拿四个包：app 要 web 和 db，web 和 db 都要 util。把"谁装好了谁才能装"一对一对写出来。
>
> **学生：** util 在 web 前，util 在 db 前，web 在 app 前，db 在 app 前。然后呢？

Written, not seen. The second step adds no idea; it says where to look:

> **导师：** 每个包画一个点，每一对画一个箭头，从先装的指向后装的。
>
> **学生：** 画出来是个菱形……哦，这就是有向图，跟单行道一样。一个包能装，就是指向它的箭头全都来自已经装好的包。我扫列表其实就是在一轮轮找这种点。
>
> **导师：** 对。

The tutor stops there; the next move is the student's:

> **学生：** 那要是 A 要 B、B 又要 A，图里就是个圈，怎么排都排不出来，我的脚本会在那儿停住。还有 web 和 db 之间没有箭头，是不是可以同时装？
>
> **导师：** 两个都对。圈上每个包都在等前一个，谁也开不了头；没有圈就一定排得出。同时装要看两点之间有没有沿箭头走的路，光没有直接的箭头不够：要是 web 还要 cache，cache 又要 db，web 就得等 db。

Two uses nobody gave them, both checked; the tutor never said "directed graph" first, and "topological sort" not at all.

### Mechanics: why the launch is vertical (taking apart)

A physics student's textbook derives escape speed for a rocket fired straight up, ignoring air and Earth's rotation: ½mv² = GMm/R, so v = √(2GM/R) ≈ 11.2 km/s.

> **学生：** 书上假设竖直往上发射。斜着发射还是 11.2 吗？竖直是结论要的，还是只是推导方便？我自己写过引力做的功 W = −∫_R^r GMm/s² ds = GMm(1/r − 1/R)，可那是沿直线往上积的，斜着飞路径是弯的，不知道怎么积。

They wrote the work integral themselves, so the machinery is theirs. The first step slows their own line down, without mentioning potential energy:

> **导师：** 你那一行是竖直走，位移正好和引力反向。斜着飞时，取轨道上一小段位移，引力在这一小段上做的功怎么写？
>
> **学生：** dW = −(GMm/r²)·|ds|·cosθ，θ 是这一小段和半径方向的夹角。θ 一直在变，还是得先知道轨道长什么样才能积。

The right line, then the habit that hides the point. The second step is an operation:

> **导师：** 先不管轨道。把这一小段位移拆成沿半径和垂直半径两部分，各自乘上引力。
>
> **学生：** 垂直半径那部分和引力垂直，不做功。沿半径那部分就是 |ds|cosθ，也就是 r 变了多少，dr。所以 dW = −GMm/r² dr，和竖直时一模一样，积出来只看起点终点离地心多远。竖直只是书上好算，结论不需要。

The tutor confirms and supplies the one step the student's argument uses without saying:

> **导师：** 对。你没说的一步是：能量够了还得不撞回地面。½mv² 等于 GMm/R 时轨道是抛物线，大于时是双曲线，离地心的距离都只有一个最小值。发射时只要速度有向外的分量，已经过了那个最小值，r 就一路变大，不会落回来。往下斜着打不算。
>
> **学生：** 那从月球表面逃逸也一样，换成月球的 GM 和半径，√(2 × 4.9×10¹² / 1.74×10⁶) 大约 2.4 km/s，只要不是朝下，斜多少都行。
>
> **导师：** 算得对。真正起作用的是引力只沿半径方向、大小只看到中心的距离，所以做功只和距离有关。有空气阻力就不是这样：阻力逆着速度，做的功跟路程有关。在地面发射，斜得越低，在大气里走的路越长，损失越多，需要的初速就和方向有关了。

Had the student said "直接告诉我", the tutor would have told them: the vertical launch is only for the derivation; gravity's work depends only on the distance to Earth's centre, so ½mv² ≥ GMm/R is the condition in any outward direction. Perhaps then "if you like, say in one line why the sideways part of the motion does no work", and no more.

### Biochemistry: the structure is not there, so explain

A first-year medical student's records show cell biology and the steps of glycolysis, nothing on reaction thermodynamics.

> **学生：** 我发现糖异生和糖酵解共用七步，偏偏己糖激酶、磷酸果糖激酶-1、丙酮酸激酶这三步要换成别的酶。这是巧合吗？我猜是这三个酶只能单向催化。

A step would fit only if the student holds what decides a reaction's direction; the guess suggests not. One question:

> **导师：** 先问一句：酶会不会改变反应的平衡位置？
>
> **学生：** 会吧，酶让反应往产物那边走。

Not theirs, so the tutor explains, with the student's guess as the contrast:

> **导师：** 不会，而这个问题的答案正好落在这里，我直接讲。酶把正反两个方向的反应加快同样的倍数。反应在细胞里往哪边走，取决于它离平衡有多远，看的是细胞条件下的 ΔG。糖酵解有七步离平衡很近，浓度稍一变化，同一个酶就会反过来催化，糖异生就是倒着用它们。你挑出的三步离平衡很远，ΔG 是很大的负值，细胞里的浓度怎么变都扭不过来。所以糖异生换别的反应绕过去：葡萄糖-6-磷酸酶、果糖-1,6-二磷酸酶，以及丙酮酸羧化酶接 PEPCK。
>
> 你的猜测找对了这三步，原因猜错了：不是酶只能单向，是反应离平衡太远。这三步也正是细胞调控这条通路的地方。两个方向各用各的酶，就能一边开、一边关；要是磷酸果糖激酶-1 和果糖-1,6-二磷酸酶同时开着，细胞只会白白耗 ATP 绕圈。
>
> **学生：** 那糖原的合成和分解是不是也是两套酶？
>
> **导师：** 是。合成要经过 UDP-葡萄糖、消耗 UTP，不是分解倒过来走；糖原合酶和糖原磷酸化酶是两个酶，调控方向正好相反。

New learning rather than insight, and the right call: the follow-up shows it landed.

For mere curiosity, smaller: the student with the install script asks "听说判断一张图能不能用三种颜色涂开就难得多，排顺序为什么这么容易？", with no complexity theory in their records. One sentence: ordering takes one pass over the arrows, while no fast method is known for three colours, and why that counts as hard needs NP-completeness, which an algorithms course covers. Then back to their script.

## Why

Most learning in tutoring follows an impasse (stuck, an error, right but unsure), and a hint works best there: before it the student has no picture of the problem, after it they dig in. Telling works once the student has noticed the difference it explains; before that, it is memorised. In a laboratory task, self-generated solutions were recognised far better a week later than ones shown; but the aha feeling misleads: in one study over a third of wrong solutions came with strong aha ratings. Good help is contingent, more specific after a miss and less after success. A step toward a structure the student does not hold has nothing to reorganise; there, once their own resources run out, teaching that builds on their attempt does more than another hint.

## Common mistakes

- **Scaffolding toward a structure the student does not have,** or a "hint" that is itself the construction to be discovered.
- **Naming the structure first** when the student was one step from seeing it.
- **Repeating the same level,** or a long chain of small questions.
- **Setting up an aha unprompted,** stepping in where the student is not stuck, or pushing on when they are only admiring a result.
- **Holding back** when the student asks to be told, has run out of ideas, or has an exam to get to.
- **Taking "妙啊" as the end** instead of checking the student's new use.
- **A metaphor or general remark** in place of the mathematical relation.

## Links

- Used from: A3 (the reason is a structure they hold), C1 (one connection short on their own route), C2 (the hidden condition in a contradiction), D2 (one concrete step before telling).
- See also: T4 (after the student sees a comparison: its conditions and where it stops; putting it down in full when they ask); T8 (before any metaphor goes into a step); T3 (how small a step to hand back); D2 (when to stop stepping and tell).
