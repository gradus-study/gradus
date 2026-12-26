<!-- version: 6 -->
<!-- Technique page, opened only through links from situation pages and planner core; read-only for the planner; returned by open_page("T5"). -->
<!-- why scaffolding has conditions: insight is a reorganisation of what the student already holds, by connecting (recognising an instance of a structure they have) or taking apart (seeing which conditions carry the weight), so a step toward a structure they do not have has nothing to work on. The evidence is a new use the student makes that checks out; an aha feeling or a restatement is not evidence. Whether the structure is theirs is judged from their first step or a discriminating question, never "do you understand?". -->
<!-- why it hands over to T4: when the connection is to another representation or a same-form system, the step sets the two side by side and the student recognises it; T4 then checks it and adds the conditions and where it stops. -->
<!-- why when to stop stepping and tell is described by the student's state, not by a number of misses: the same count means different things for different students. -->
<!-- why leaving the last step of a derivation is T3's: it completes an argument the student is carrying, on the tutor's initiative once the student's own steps show they hold the earlier ones; that has adjacent support, from worked examples rather than dialogue (trying each next step before it is shown, with young adults, van den Broek et al. 2025; fading by performance, with secondary-school pupils), against one null result with engineering undergraduates and, with apprentices, predicting the next step no better overall than explaining the last (Meier et al. 2023; sources on T3), while no study of setting up an insight in mid-conversation unasked was found, so that stays excluded here. -->
<!-- src (literature): VanLehn et al. 2003 (p.220, p.240, p.243–245): impasses (stuck, error, correct but uncertain) precede most learning; let the student try; explain after they have tried and failed. Moss, Kotovsky & Cagan 2011 (p.140, p.145): a hint helps most at the impasse; past it, fixation grows. Wood & Middleton 1975 (p.188); Wood & Wood 1999 (p.154, p.167): contingent help, one level more after failure, less after success; a student who needs only the merest hint is at a different level. Schwartz & Bransford 1998 (p.475, p.477): telling works once the student has noticed the distinction; without readiness it is memorised. Kalyuga 2003 (p.27); Razzaq & Heffernan 2009: less guidance for stronger students. Kalyuga & Sweller 2005 (p.85): the first step shows which knowledge the student is using. Graesser, Person & Magliano 1995 (p.509–510): comprehension checks are unreliable; ask a discriminating question. Kizilirmak et al. 2015 (PDF p.9, perceptual task): self-generated solutions recognised a week later 78% vs 41% for solutions seen. Danek & Wiley 2017 (p.7): 37% of wrong solutions carried high aha ratings. Kapur 2016 (p.5): when the student's own resources run out, teach, building on their attempt. -->
<!-- cases: Programming case: situation from the Wikipedia Reference Desk archive, Computing, 2023 July 16, "Combining multiple lists into one", en.wikipedia.org/wiki/Wikipedia:Reference_desk/Archives/Computing/2023_July_16, CC BY-SA 4.0, situation only, nothing quoted or translated; and MIT OpenCourseWare 6.006 (Fall 2011), lecture 14, ocw.mit.edu/courses/6-006-introduction-to-algorithms-fall-2011/, CC BY-NC-SA 4.0, moves only. Taken: several ordered lists to be merged into one, recast there as recovering an alphabet from fragments; a small example helped the asker; a reply that only named topological sort did not, and the asker said they did not understand it or whether it was the same as an earlier answer; 6.006 gives the name after the procedure. Changed: that asker had no graph theory and did not see the structure; here the student holds directed graphs and sees it after two steps, the bare naming kept as the tutor's first reply; fragments, letters and wording new. Checked: pairs 甲→乙, 乙→丁, 乙→丙, 丙→丁; sources removed in turn give 甲乙丙丁; a cycle leaves no first element, an acyclic graph always has an order; the order is unique exactly when each round has one source, equivalently a path through every vertex; 甲乙 and 甲丙 alone allow both orders; ordering takes time linear in letters plus pairs, three-colouring is NP-complete. Mechanics case: line of thought from Galileo, Dialogues Concerning Two New Sciences, tr. Crew and de Salvio (1914), Third Day, p.169–172, archive.org/details/dialoguesconcer01galigoog, public domain. Taken: the assumption that speed at the bottom of a smooth incline depends on the height and not the slope, and his pendulum whose string catches on a nail and still rises to its starting height. Changed: there the teacher demonstrates; here the student reaches the slope result in two steps from their own work formula and brings the nail pendulum as their own new use; nothing translated. Checked: on a straight incline W = mg (h/sin θ) sin θ = mgh; on any path dW = mg dh; the normal force and string tension are perpendicular to the velocity; ½mv² = mgh, v = √(2gh); 30° kinematics a = g/2, length 2h, v² = 2gh; friction does path-dependent work. Biochemistry case: situation and moves from MIT OpenCourseWare 5.07SC (Fall 2013), session 19, ocw.mit.edu/courses/5-07sc-biological-chemistry-i-fall-2013/, CC BY-NC-SA 4.0. Taken: a pathway read as another run backwards; the steps that cannot be reversed in the cell, and the separate enzymes that go round them, explained outright. Changed: there a lecture on gluconeogenesis with no student; here glycogen, with the student's guess, the one checking question and the student's follow-up on gluconeogenesis; wording new. Checked: an enzyme raises forward and reverse rates by the same factor, K unchanged; glycogen phosphorylase is near equilibrium (ΔG°′ about +3 kJ/mol) and reversible in vitro, driven toward breakdown in cells by a high ratio of inorganic phosphate to glucose-1-phosphate; synthesis via UDP-glucose from UTP, pyrophosphate hydrolysed; glycogen synthase adds the glucose; glucagon and adrenaline activate phosphorylase through phosphorylation and inactivate glycogen synthase; running both wastes UTP; hexokinase, PFK-1 and pyruvate kinase far from equilibrium, the other seven glycolytic steps near it. -->

# T5 Scaffolding toward insight

Technique page. Situation pages link here: A3, C1, C2, D2, when the student holds the structure that would answer their question. How to put down one or two steps so the student makes the connection themselves, and when not to.

## What it is for

Sometimes the student has everything needed and lacks only a reorganisation: seeing that the thing in front of them is an instance of a structure they hold, so its properties come for free (connecting), or seeing which conditions in an argument carry the weight and which are artefacts of the proof (taking apart). Told "this is just a directed graph", the student has a sentence; seeing it themselves, they can use directed graphs on the new thing, and remember it far better.

The evidence is what the student does next: a use they make on their own (a second instance, a generalisation, a shortcut), which the tutor checks. "原来如此" or "妙啊" is a cue to look, not evidence; students feel it about wrong conclusions too.

## When it applies

All three hold:

- **The student is at a point:** stuck at one place in their own attempt, asking why a step holds, or remarking on a coincidence. Not in the middle of a smooth stretch, and never as a set-up the tutor arranges unasked. Leaving the last step of a derivation the student is already carrying forward with you is not a set-up and not this page: T3.
- **The structure is already theirs,** judged from what they have written, their learning records, or one question whose answer differs depending on whether they have it. "懂了吗" and "学过吗" are not evidence.
- **They have not asked to be told,** are not racing an exam, and have not been going round this point for several turns. Then tell (B1, D2).

When the structure is not theirs, a step has nothing to grip: explain instead, using the student's attempt as the contrast, what their guess got right and what it lacked. When they are only curious about a connection that needs something they have not learned, say in one sentence what it needs and where they would meet it.

## What experienced teachers do

The first step is the smallest thing that puts the material next to the structure: the smallest instance written out, one line of the student's own working taken slower, a list of what we have and what we assume. It does not name the structure.

After a miss, the next step is more specific, not a rewording: an operation they can do right now ("draw each pair as an arrow from the one that comes first", "split the small displacement into its vertical and horizontal parts"), never a second question at the same level. After a catch, the teacher steps back to a one-line confirmation. When the student sees the difference but cannot name it, or has tried and still does not see it, the teacher names it. When a concrete operation has missed too and nothing more specific is left short of the answer, the teacher explains directly, with the reason.

When the connection is to another representation the student has learned, or to a system they know that obeys a relation of the same form, the step sets the two side by side and leaves the recognising to them; once they see it, T4 is for checking it and adding what recognition leaves out, the conditions and where the two part.

A strong student often needs only a verdict and the one gap; a student with less behind them needs the concrete step sooner. If the student says "直接告诉我", the teacher tells, and may end by asking for one sentence on why it holds, without pressing. When the student makes a new use, the teacher checks it; if it is half right, the teacher says which half (C1).

## Cases

### Programming: letter order as a graph (connecting)

A student is doing a programming exercise: recover the order of an unknown alphabet from a few fragments, each already in the right order. Their records show a graph theory course, met as maps and shortest paths.

> **学生：** 有道题：一种文字的字母顺序不知道，只给几段排好序的片段，比如“甲乙丁”“乙丙”“丙丁”，要拼出完整的顺序。我现在是把所有排列都试一遍，看哪个跟每段都不矛盾，小数据能过，大一点就超时。
>
> **导师：** 这是拓扑排序，可以做到和片段总长度成正比的时间。
>
> **学生：** 拓扑排序听说过，没懂。跟我试排列是一回事吗？

The name gave the student a word and nothing to do with it. The answer is probably theirs all the same; one question checks whether they hold direction on edges, not whether they remember the course:

> **导师：** 先不管这个词。地图上有单行道，你们图论里怎么画？从 A 能走到 B，能不能推出从 B 能走回 A？
>
> **学生：** 边带方向，画成箭头，有向图。推不出，单行道就回不来。

Directed graphs are in hand. The first step is the student's own smallest instance, without the words "directed graph":

> **导师：** 回到你那三段。把每段里“谁紧挨在谁前面”一对一对写出来。
>
> **学生：** 甲在乙前，乙在丁前，乙在丙前，丙在丁前。然后呢？

Written, not seen. The second step adds no idea; it says where to look:

> **导师：** 每个字画一个点，每一对画一个箭头，从在前的指向在后的。
>
> **学生：** 哦……这就是有向图。排第一的就是没有箭头指向它的那个，甲。把甲拿掉，再找没有箭头指向的，乙，然后丙、丁。根本不用试排列。
>
> **导师：** 对。

The tutor stops there; the next move is the student's:

> **学生：** 那要是还有一段“丁甲”，图里就成了一个圈，谁也排不了第一，说明片段本身矛盾。还有，这题为什么只拼得出一种？是因为甲乙丙丁正好连成一条箭头链吗？
>
> **导师：** 两个都对。圈上每个字都在等前一个；没有圈就一定排得出。每一轮都只有一个点没有箭头指向它，排法就只有一种，这和有一条箭头链经过所有点是一回事。要是只给“甲乙”“甲丙”，乙和丙之间没有箭头，谁先都行。你一轮轮拿掉没有箭头指向的点，就是开头那个词说的拓扑排序。

Two uses nobody gave them, both checked. The name at the start had done nothing; at the end it is attached to a procedure the student now has.

### Mechanics: why the slope does not matter (taking apart)

A physics student's textbook finds the speed at the bottom of a smooth 30° incline, from rest at height $h$, with kinematics: $a=g\sin30^\circ$, the length is $2h$, so $v^2=2\cdot\frac g2\cdot2h$ and $v=\sqrt{2gh}$.

> **学生：** 书上用 30° 的光滑斜面推出到底的速度是 √(2gh)。换个角度还是这个吗？是结论本来就跟角度无关，还是 30° 只是好算？要是滑道是弯的，加速度一直在变，我就不会算了。功我会算，W = Fs cosα。

They wrote the work formula themselves, so the machinery is theirs. The first step puts their own line to work, without mentioning energy:

> **导师：** 就用你那个式子，算重力在一段直斜面上做的功，倾角是 θ，高度是 h。
>
> **学生：** 斜面长 h/sinθ，重力和斜面的夹角是 90°−θ，cos 就是 sinθ。W = mg · (h/sinθ) · sinθ = mgh，θ 约掉了！那直的斜面多斜都一样。可弯的还是不会，每个地方的夹角都不一样。

Half caught: the straight slope is seen, and the habit of following the path still hides the point. The second step is an operation:

> **导师：** 在弯的滑道上取很小的一段，把这一小段位移拆成竖直和水平两部分，各自乘上重力。
>
> **学生：** 水平那部分和重力垂直，不做功。竖直那部分就是高度降了多少，dW = mg·dh。一段段加起来还是 mgh，跟形状没关系。30° 只是书上好算。

The tutor confirms and supplies the one step the student's argument uses without saying:

> **导师：** 对。你没说的一步是支持力：它一直垂直于滑道，也就垂直于运动方向，不做功。所以动能全来自重力的 mgh，½mv² = mgh，到底时 v = √(2gh)。
>
> **学生：** 那单摆的线中途碰到一颗钉子，摆球改走一段更小的圆弧，它也还是升回原来的高度？拉力也一直垂直于速度。
>
> **导师：** 对，只要线一直绷着。起作用的是：重力做的功只看高度变了多少，别的力都和运动方向垂直。有摩擦就不是这样：摩擦力逆着运动方向，做的功和走过的路有关，坡越缓路越长，损失越多，到底的速度就和坡度、形状有关了。

Had the student said "直接告诉我", the tutor would have told them: the 30° is only for the derivation; gravity's work depends only on the drop in height and the normal force does none, so $v=\sqrt{2gh}$ on any smooth slide from rest. Perhaps then "if you like, say in one line why the normal force does no work", and no more.

### Biochemistry: the structure is not there, so explain

A first-year medical student's records show cell biology and the steps of glycolysis and of glycogen breakdown and synthesis, nothing on reaction thermodynamics.

> **学生：** 糖原磷酸化酶把糖原拆成葡萄糖-1-磷酸，那合成糖原的时候让它倒过来跑不就行了？书上偏偏又绕一圈搞个 UDP-葡萄糖，我猜是这个酶只能单向。

A step would fit only if the student holds what decides a reaction's direction; the guess suggests not. One question:

> **导师：** 先问一句：酶会不会改变反应的平衡位置？
>
> **学生：** 会吧，酶让反应往产物那边走。

Not theirs, so the tutor explains, with the student's guess as the contrast:

> **导师：** 不会，而这个问题的答案正好落在这里，我直接讲。酶把正反两个方向的反应加快同样的倍数，反应往哪边走，看它在细胞条件下离平衡有多远。磷酸化酶这一步本身离平衡不远，在试管里确实能倒过来跑，所以不是酶只能单向。可细胞里无机磷酸比葡萄糖-1-磷酸多得多，这一步就被推向分解。
>
> 要合成，细胞另走一条路：葡萄糖-1-磷酸先和 UTP 生成 UDP-葡萄糖，放出的焦磷酸马上被水解掉，整条路就大大偏向合成；再由糖原合酶把葡萄糖接到糖原上。两个方向各用各的酶，还能一边开、一边关：激素让磷酸化酶开着的时候，糖原合酶正好被关掉。要是两边同时开着，细胞只会白白耗掉 UTP 绕圈。
>
> **学生：** 那糖酵解和糖异生也是这样吗？有三步要换酶
>
> **导师：** 是。共用的七步离平衡近，同一个酶两个方向都用；己糖激酶、磷酸果糖激酶-1、丙酮酸激酶这三步离平衡很远，糖异生换别的酶绕过去。

New learning rather than insight, and the right call: the follow-up shows it landed.

For mere curiosity, smaller: the student with the alphabet exercise asks "听说判断一张图能不能用三种颜色涂开就难得多，排顺序为什么这么容易？", with no complexity theory in their records. One sentence: ordering takes one pass over the arrows, while no fast method is known for three colours, and why that counts as hard needs NP-completeness, which an algorithms course covers. Then back to their exercise.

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
- See also: T4 (after the student sees a comparison: its conditions and where it stops; putting it down in full when they ask); T8 (before any metaphor goes into a step); T3 (how small a step to hand back, and leaving the last step of a derivation); D2 (when to stop stepping and tell).
