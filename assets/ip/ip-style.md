# HIT 公众号 IP 形象规范 V1

> V1。`icon.jpg` 是团队确认的原图。两位角色的出图参照见 V1 设定图，同场身高按已确认的 40% 比例执行。

## 参考素材

| 文件 | 用途 |
| --- | --- |
| [团队确认的原图](../icon.jpg) | 原始造型与插画质感参考 |
| [V1 角色设定图](character-sheet-v1.png) | 核对正面、45°、表情、基础色与同场身高 |
| [老师傅 45°](elder-45.png) | 独立透明全身像，可用于排版或作为老师傅的出图参考 |
| [小机器人 45°](robot-45.png) | 独立透明全身像，可用于排版或作为小机器人的出图参考 |

## 角色怎么画

| | 老师傅 | 小机器人 |
| --- | --- | --- |
| 出镜分工 | 主角。用现场案例讲解问题，偶尔用一个眼神或一句话带出幽默感。 | 搭档。替新人提问、演示操作、对观察到的现象作出反应。 |
| 脸和轮廓 | 圆润的大光头、粗白眉、深棕色眼睛、分成两瓣的白色上唇胡须和垂下的白长须。眉形可以随情绪微调。 | 白色圆角头壳、顶盖、圆形侧耳、深色圆角面屏。脸部表情用两枚蓝色图形眼睛表达。 |
| 常服 | 灰褐色交领长袍，带宽袖、布腰带和深色布鞋。长袍下摆与鞋是本轮补画的设定。 | 茶褐色交领短袍、深棕腰带、浅色裤脚和白色手部。现代医院场景也穿这身常服。 |
| 表情 | 专注时目光聚焦，思考时视线侧移、微抬一侧眉，会心一笑时眼神柔和、嘴角微扬。 | 开心用两道上拱线，疑问用一拱一斜，惊讶用两个圆环。表情保持在面屏内。 |
| 基础色 | 肤色 `#F5C49F`、白眉与须 `#EFE0D9`、袍服 `#78605A`、布鞋 `#44342F`。 | 机壳 `#F0E4E2`、面屏 `#24232D`、蓝光 `#78DDFF`、短袍 `#825E4F`。 |

同一地面、距镜头相同的站姿下，小机器人约为老师傅全高的 **40%**。身高由头顶量至鞋底。工作场景可以让老师傅坐在桌边、机器人站在桌面上对话。漫画可以先用全身镜头交代体型，再切到能看清两张脸的中景。两位角色都可以单独出镜。

保留原图的卡通比例、柔和阴影、细致线条与偏暖色调。上表颜色用于素底标准图的对照，场景光可以随地点与时间变化。寺院、笔记本、扫帚和书堆按主题取用。现代场景可以使用医院信息科、工作站和终端等元素。

## 文章出图和验收

1. 出图时附上出镜角色的独立 PNG。双人封面同时附两张 PNG，可再加设定图约束身高。提示词写清场景、动作、镜头和标题留白。
2. 审图先对照标准像。核对老师傅的头形、眉须、袍服，以及机器人的头壳、圆耳、面屏、蓝眼和短袍。同一景深的双人画面另外核对身高关系。单独出镜时也应能认出角色。
3. 封面题目用排版叠加。将完成的封面缩到列表预览大小检查标题区和人物辨识度。正文图按文章栏宽检查，表情和主要动作应清晰可读。


## 应用示例

[《SQL 报喜太早》](sql-count-comic.png)使用四格竖排，中文对白放在画格内的气泡里，由尾巴指向说话人。老师傅在最后一格讲清 `COUNT(*)` 和 `COUNT(result)` 的区别。示例数据每张单一行，未回写的两张单在画面里标作 `NULL`。

## V1 样张安排

- 封面。老师傅和机器人在医院信息科讨论一条未回写的接口消息。老师傅站在工作站旁指向屏幕，小机器人站在桌面上抬眼追问。构图上给标题留出干净区域。
- 正文。机器人单独在终端核对消息状态。换一个镜头和姿势，用衣服、机壳和面屏验证脱离双人构图也能辨认。屏幕用简洁的状态图形表达，使用虚构界面。

## 本轮生成提示词

角色原画使用 Codex 内建 ImageGen。先以原图生成两张独立标准像，再以各自的标准像和原图生成正面及表情。以下保留本轮提示词，便于后续调整和复现。

<details>
<summary>SQL 四格漫画底图</summary>

```text
Use case: identity-preserve. Reframe this warm full-color four-panel Korean webtoon / Japanese manga artwork for actual in-frame dialogue lettering. The first image is the precise comic edit target and narrative reference. Images 2 and 3 lock the two IP character identities, headshapes and costumes. Keep the four story beats, title-free and wordless. Landscape 3:2 output, exact 2×2 arrangement, a clean thin white + divider at the canvas center, four equally sized panels and no outer border. Exceptionally important use of space: IN EACH of the four panels reserve the TOP 33 PERCENT for large speech balloons that will be placed by a letterer. The upper third is quiet continuous set design, pale lightly toned hospital window glass or wall, all the way from left to right; it is fully part of that panel's illustration, not a white stripe. NO HEAD, body, face, hand, props, ceiling decoration or strong contrast within the top third. Deliberately pull the camera back and lower the framing to achieve this. Keep the upper third very clearly vacant even for closeups. Paint detailed subjects and desk mainly below that line, filling the bottom 67% effectively without clutter. Do not draw actual balloons, white ovals, placeholder text, writing, characters, digits or numbers yourself.
Upper left: left-side seated bald elderly man with thick white eyebrows, long double-lobed white moustache and white beard, dusty gray-brown crossed robe, speaks to the very small white round-headed robot standing at right on a wooden desktop. His right palm opens up toward robot. Robot has black face-screen with two expressive cyan arcs, circular ear disc and short tea-brown robe. Crown of elder should be vertically about 37% down into panel. 
Upper right: dramatic single robot reaction, jubilant with smiling cyan eyes and one mitten fist raised, centered slightly right of center below top third. Keyboard and silhouette of monitor in lower corner only. A wood desk. Happy leaning posture.
Lower left: mostly show the desk with three clearly distinct paper slips arranged side by side in the foreground, ONLY ONE slip with a bright teal checkmark, the other two blank. Elder bends in from left below top third, his hand points to checked slip. Robot on right looks startled. Place both heads below reserved upper third, do not hide papers. 
Lower right: a double reaction, elder seated on lower left smiles over his small teacup in left hand, robot sits on lower right on the desk sheepishly rubbing the round side of its head. Both heads below 36% of panel depth; the top third on BOTH sides needs to stay open for two separate dialogue balloons, one over each character. 
Preserve the original four-panel art's warm hand-drawn chibi identity, character design, muted textured robe, sunny window-lit hospital IT office in soft blue, firm thin outline, expressive camera changes and softly shaded colors. The robot is a desktop-scale 40%-height companion, not a full-size adult. No other characters, text, lettering, digit symbols or watermarks anywhere.
```

</details>


<details>
<summary>老师傅 45° 全身</summary>

```text
Use case: stylized-concept. Asset: a single, fully visible transparent PNG production character model, portrait crop. The supplied image is the approved character and art-style reference. Use ONLY the bald elderly man seated on the left in that image. Draw him standing normally in a three-quarter 45-degree view towards screen right, eye-level, full body head to soles, hands gently relaxed at sides, slight friendly closed-mouth expression with unchanged face geometry. Match the exact head and shape language: very large broad smooth peach bald dome, prominent single near ear, narrow warm dark-brown anime eyes under thick swept-back white eyebrows that turn down toward the center, distinct two-lobed white moustache and fine long tapered white beard with wispy cheek strands. Rounded chibi build, big head, about 2.4 heads from crown to soles. Add what the table hid: a muted dusty gray-brown wrap-front ankle-length traditional Chinese robe with crossed taupe lapels, wide sleeves, discreet tied waist and dark plain round cloth shoes. Match the reference's crisp warm dark contour, hand-drawn gentle tonal texture and soft warm shadow. Keep the generous peach dome and spirited, mildly amused features rather than generic solemn grandfather. Uniform soft illumination. No props, glasses, costume decoration, symbols, writing, background, floor or cast shadow. Centered fully isolated, generous outer clearance, real transparent alpha.
```

</details>

<details>
<summary>小机器人 45° 全身</summary>

```text
Use case: stylized-concept. Asset: a single, fully visible transparent PNG production character model, portrait crop. The supplied image is the approved character and art-style reference. Use ONLY the small robot on the right. Draw it standing normally in an eye-level three-quarter 45-degree view towards screen left, face and body facing same direction, soles visible, relaxed empty white mitten hands, like the supplied robot standing upright. Match reference identity exactly: a broad smooth rounded-rectangle white head shell, clear border around one near-black glass rounded-rectangle face panel, small white raised smooth crown cap, white circular mechanical ear disc visible on viewer right, two cyan-blue upward arcs on the face screen. Broad oversized head about 45 percent of standing height and short squat body. The same muted tea-brown crossover short robe, slightly lighter muted leather-brown broad crossed lapel, dark brown cloth belt, visible off-white ankle cuffs and simple dark-brown flat soles. Crisp deep warm linework, soft warm hand-painted anime/chibi gradients and restrained fabric texture as the supplied reference. Solid white shell and mittens. No mouth, no 3D rendering, no broom, no props, no decorative sparks, no letters, no floor, no cast shadow. Full body with generous outer clearance. Actual transparency, isolated asset.
```

</details>

<details>
<summary>老师傅正面与表情</summary>

```text
Use case: stylized-concept. Asset: unlabelled reusable elder model-sheet artwork on true transparent alpha, landscape 3:2. Image 1 is the APPROVED 45-degree elder character drawing and sole identity/clothing reference. Image 2 is the original tonal style reference. Render EXACTLY four disconnected components within a precise invisible 2×2 regular grid with wide central and outer gutters, blank outside all components. Upper left quadrant: one neutral STRAIGHT FRONT facing full body head to soles, same stance and clothes as Image 1 after physically rotating him, both ears visible, preserve his face and head-to-body proportions and white beard outline, complete short cloth shoes. Upper right quadrant: head and upper shoulders, three-quarter view, focused eyes. Lower left quadrant: head and upper shoulders in the same 45-degree view, thinking, eyes slightly aside, one eyebrow very lightly raised, mouth closed, no hand in face. Lower right quadrant: same head and upper shoulders in 45-degree view, knowing gentle smile, eyes open. All three busts have the full oversized bald dome and beard shape, and consistent angled view and head size. Each locks to original heavy swept-tapered white brows, narrow dark brown eyes, prominent ears, double moustache distinct from long white beard, gray-taupe crossover robe as referenced. Soft textured chibi drawing matching Image 1. Isolated, actual transparency with large clear gutter, no props, text, labels, ground, shadow or graphic frame. Every item wholly inside its own quadrant, with generous space around each silhouette.
```

</details>

<details>
<summary>小机器人正面与表情</summary>

```text
Use case: stylized-concept. Asset: unlabelled reusable robot model-sheet artwork on true transparent alpha, landscape 3:2. Image 1 is the APPROVED 45-degree robot character drawing and sole identity/clothing reference. Image 2 is the original tonal style reference. Render exactly four disconnected components within a precise invisible 2×2 regular grid with clear central and outer gutters. Upper left quadrant: one neutral STRAIGHT FRONT facing full body head to soles, same stance and brown crossover short robe and mittens as Image 1, shell facing front symmetrically, ends of belt visible, eyes as two cyan arcs. Upper right quadrant: head-only at exact same angle/head size as the other two, reference 45-degree view, happy eyes as two upward cyan arcs. Lower left quadrant: 45-degree head-only, questioning eyes, two asymmetrical cyan eye marks, one raised and one tilted, no separate question mark. Lower right quadrant: 45-degree head-only, surprised eyes, two round small cyan-blue luminous rings. Consistent white rounded rectangle shell, white raised crown cap, near-black rounded rectangle screen, right ear disc, pure cyan expressions. Match Image 1 warm soft hand-painted chibi line and shading. No mouths, symbols outside the screen, props, floor, cast shadow, text or panel dividers. Every item wholly within its own quadrant, generous spacing around each silhouette. Transparent alpha.
```

</details>
