import { render } from 'preact';
import { enableColumnResize } from '@shared/column-resize';
import { App } from './app';
import './styles.css';

const root = document.getElementById('app');
if (root) {
  render(<App />, root);
  enableColumnResize(root);
}
