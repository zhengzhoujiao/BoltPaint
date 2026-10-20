// Keep browser diagnostics static: Error/Axios objects can contain credentials.
const fs = require('node:fs');
const path = require('node:path');
const ts = require('../webApp/node_modules/typescript');

function inspectSource(source, filename = 'source.tsx') {
  const tree = ts.createSourceFile(filename, source, ts.ScriptTarget.Latest, true);
  const findings = [];
  function visit(node) {
    if ((ts.isPropertyAccessExpression(node) || ts.isElementAccessExpression(node))
        && ts.isIdentifier(node.expression) && node.expression.text === 'console') {
      const call = node.parent;
      const method = ts.isPropertyAccessExpression(node) ? node.name.text : '';
      const safe = ['warn', 'error', 'info', 'log', 'debug'].includes(method)
        && ts.isCallExpression(call) && call.expression === node
        && call.arguments.every(arg => ts.isStringLiteral(arg) || ts.isNoSubstitutionTemplateLiteral(arg));
      if (!safe) {
        findings.push({ file: filename, line: tree.getLineAndCharacterOfPosition(node.getStart(tree)).line + 1 });
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(tree);
  return findings;
}

function checkProject(root) {
  const findings = [];
  function walk(dir) {
    for (const item of fs.readdirSync(dir, { withFileTypes: true })) {
      if (['node_modules', 'dist'].includes(item.name)) continue;
      const file = path.join(dir, item.name);
      if (item.isDirectory()) walk(file);
      else if (/\.tsx?$/.test(file)) {
        findings.push(...inspectSource(fs.readFileSync(file, 'utf8'), path.relative(root, file)));
      }
    }
  }
  walk(path.join(root, 'webApp'));
  walk(path.join(root, 'manage', 'src'));
  return findings;
}

module.exports = { inspectSource, checkProject };
if (require.main === module) {
  const findings = checkProject(path.resolve(__dirname, '..'));
  // Locations only: never echo the source arguments that caused a finding.
  for (const item of findings) console.error(`${item.file}:${item.line}: browser log must use static messages`);
  if (findings.length) process.exitCode = 1;
  else console.log('Frontend privacy check passed');
}
