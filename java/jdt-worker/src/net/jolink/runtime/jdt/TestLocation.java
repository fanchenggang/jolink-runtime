package net.jolink.runtime.jdt;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.eclipse.jdt.core.JavaCore;
import org.eclipse.jdt.core.dom.*;

/** Map a source line to declarations. The test framework decides which are tests. */
final class TestLocation {
    static String read(String source, int line, String level) {
        ASTParser parser = ASTParser.newParser(AST.getJLSLatest());
        Map<String, String> options = JavaCore.getOptions();
        JavaCore.setComplianceOptions(level, options);
        parser.setCompilerOptions(options);
        parser.setSource(source.toCharArray());
        CompilationUnit unit = (CompilationUnit) parser.createAST(null);
        List<String> types = new ArrayList<>();
        List<String> methods = new ArrayList<>();
        String pkg = unit.getPackage() == null ? "" : unit.getPackage().getName().getFullyQualifiedName() + ".";
        unit.accept(new ASTVisitor() {
            @Override public boolean preVisit2(ASTNode node) {
                if (node instanceof AnonymousClassDeclaration || node instanceof TypeDeclarationStatement) return false;
                if (node instanceof AbstractTypeDeclaration)
                    types.add(pkg + owner((AbstractTypeDeclaration) node));
                if (node instanceof MethodDeclaration) {
                    MethodDeclaration method = (MethodDeclaration) node;
                    if (!method.isConstructor() && method.getParent() instanceof AbstractTypeDeclaration
                            && unit.getLineNumber(node.getStartPosition()) <= line
                            && unit.getLineNumber(node.getStartPosition() + node.getLength() - 1) >= line) {
                        methods.add(pkg + owner((AbstractTypeDeclaration) method.getParent())
                                + "#" + method.getName().getIdentifier());
                    }
                    return false;
                }
                return true;
            }
        });
        return "{\"ok\":true,\"types\":" + WorkerApplication.jsonArray(types)
                + ",\"methods\":" + WorkerApplication.jsonArray(methods) + "}";
    }

    private static String owner(AbstractTypeDeclaration type) {
        String name = type.getName().getIdentifier();
        return type.getParent() instanceof AbstractTypeDeclaration
                ? owner((AbstractTypeDeclaration) type.getParent()) + "$" + name : name;
    }
}
