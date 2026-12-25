const audioExtensions = {
  'audio/wav': 'wav',
  'audio/mpeg': 'mp3',
  'audio/ogg': 'ogg',
  'audio/pcm': 'wav',
};

function pcmToWav(pcm, sampleRate) {
  const header = new DataView(new ArrayBuffer(44));
  const bytes = new Uint8Array(header.buffer);
  const encoder = new TextEncoder();
  bytes.set(encoder.encode('RIFF'), 0);
  header.setUint32(4, 36 + pcm.size, true);
  bytes.set(encoder.encode('WAVEfmt '), 8);
  header.setUint32(16, 16, true);
  header.setUint16(20, 1, true); // Linear PCM
  header.setUint16(22, 1, true); // Mono
  header.setUint32(24, sampleRate, true);
  header.setUint32(28, sampleRate * 2, true);
  header.setUint16(32, 2, true); // Bytes per frame
  header.setUint16(34, 16, true); // Bits per sample
  bytes.set(encoder.encode('data'), 36);
  header.setUint32(40, pcm.size, true);
  return new Blob([header.buffer, pcm], { type: 'audio/wav' });
}

function audioResponsePlugin({ React }) {
  const { createElement, useEffect, useState } = React;

  function AudioPreview({ content, mediaType, sampleRate, fileName }) {
    const [preview, setPreview] = useState(null);

    useEffect(() => {
      const blob = mediaType === 'audio/pcm' ? pcmToWav(content, sampleRate) : content;
      const url = URL.createObjectURL(blob);
      setPreview({ content, url });
      return () => URL.revokeObjectURL(url);
    }, [content, mediaType, sampleRate]);

    const url = preview?.content === content ? preview.url : null;
    return createElement('div', null,
      createElement('h5', null, 'Response body'),
      url && createElement('audio', { controls: true, preload: 'metadata', src: url }),
      url && createElement('div', null,
        createElement('a', { href: url, download: fileName }, 'Download audio'),
      ),
    );
  }

  return {
    wrapComponents: {
      responseBody: (ResponseBody) => function ResponseWithAudio(props) {
        const mediaType = props.contentType?.split(';')[0].trim().toLowerCase();
        const extension = audioExtensions[mediaType];
        if (!extension || !(props.content instanceof Blob) || !props.content.size) {
          return createElement(ResponseBody, props);
        }

        const headers = props.headers ?? {};
        const sampleRate = Number(headers['x-sample-rate']);
        if (mediaType === 'audio/pcm' && (
          !Number.isInteger(sampleRate) || sampleRate <= 0 || headers['x-channels'] !== '1' ||
          headers['x-sample-format'] !== 's16le' || props.content.size % 2 !== 0
        )) {
          return createElement(ResponseBody, props);
        }

        const fileName = headers['content-disposition']?.match(/filename="([^"]+)"/i)?.[1]
          ?? ('speech.' + extension);
        return createElement(AudioPreview, { content: props.content, mediaType, sampleRate, fileName });
      },
    },
  };
}

const swagger = window.SwaggerUIBundle;
const appRoot = new URL('../../', import.meta.url);
swagger({
  url: new URL('openapi.json', appRoot).href,
  dom_id: '#swagger-ui',
  layout: 'BaseLayout',
  deepLinking: true,
  showExtensions: true,
  showCommonExtensions: true,
  oauth2RedirectUrl: new URL('docs/oauth2-redirect', appRoot).href,
  presets: [swagger.presets.apis, swagger.SwaggerUIStandalonePreset],
  plugins: [audioResponsePlugin],
});
