// The "story" template: the film app/motion/cinema.py drew from generated stills (props.picture, under the public
// dir), with the shared captions on top (withFonts). Studio preview without a picture shows the plain background.
import React from 'react';
import { AbsoluteFill, OffthreadVideo, staticFile } from 'remotion';

const Story = ({ data }) => (data.picture
  ? <AbsoluteFill><OffthreadVideo src={staticFile(data.picture)} muted /></AbsoluteFill>
  : null);

export default Story;
