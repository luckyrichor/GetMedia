import { render } from 'preact';
import { enableColumnResize } from '@shared/column-resize';
import { App } from './App';
import './styles.css';

const root = document.getElementById('app')!;
render(<App />, root);
enableColumnResize(root);
