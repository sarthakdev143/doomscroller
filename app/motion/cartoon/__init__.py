"""2D cartoon animation built in code (docs: the owner's route A): vector characters on bone rigs, layered vector
sets, effects and a camera, drawn with skia on the CPU, deterministic, ~$0 a video.

- anim: easing, keyframe tracks, springs (secondary motion), smooth noise (idle life)
- paint: palettes and styled vector shapes (flat fill, one soft shade, a darker outline of even weight)
- rig: bones, poses and drawing a rigged character in depth order
- ranger: the park ranger, his face rig, hands, hats and hair (data and the functions that draw it)
- lake: the lakeshore set in parallax layers
- fx: lightning, the screen flash, cartoon fire, smoke puffs, the camera
- lightning: the lightning scene, its actions keyed to the narration's words

Characters, props, actions and effects are plain data plus functions, so a planner can pick them per line.
"""
