// The "story3d" template: the film Blender drew (app/motion/film3d.py; props.picture, under the public dir), with the
// shared captions on top (withFonts). Studio preview without a picture shows the plain background.
import React from 'react';
import { AbsoluteFill, OffthreadVideo, staticFile } from 'remotion';

const Story3d = ({ data }) => (data.picture
  ? <AbsoluteFill><OffthreadVideo src={staticFile(data.picture)} muted /></AbsoluteFill>
  : null);

export default Story3d;
