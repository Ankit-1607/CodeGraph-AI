package com.codegraph.resolver;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.github.javaparser.JavaParser;
import com.github.javaparser.ParseResult;
import com.github.javaparser.ParserConfiguration;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.ObjectCreationExpr;
import com.github.javaparser.resolution.declarations.ResolvedConstructorDeclaration;
import com.github.javaparser.resolution.declarations.ResolvedMethodDeclaration;
import com.github.javaparser.symbolsolver.JavaSymbolSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.CombinedTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.JavaParserTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.ReflectionTypeSolver;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;

public final class Main {
    private static final int PROTOCOL_VERSION = 1;
    private static final String WORKER_VERSION = "1.0.0";
    private static final ObjectMapper JSON = new ObjectMapper();

    private Main() {}

    public static void main(String[] args) throws Exception {
        JsonNode request = JSON.readTree(System.in);
        ObjectNode response = JSON.createObjectNode();
        response.put("protocol_version", PROTOCOL_VERSION);
        response.put("worker_version", WORKER_VERSION);
        ArrayNode results = response.putArray("results");
        try {
            if (request.path("protocol_version").asInt(-1) != PROTOCOL_VERSION) {
                throw new IllegalArgumentException("unsupported protocol_version");
            }
            Path sourceRoot = Path.of(requiredText(request, "source_root")).toRealPath();
            if (!Files.isDirectory(sourceRoot)) {
                throw new IllegalArgumentException("source_root is not a directory");
            }
            CombinedTypeSolver solvers = new CombinedTypeSolver(
                    new ReflectionTypeSolver(), new JavaParserTypeSolver(sourceRoot));
            JavaParser parser = new JavaParser(new ParserConfiguration().setSymbolResolver(new JavaSymbolSolver(solvers)));
            List<ParsedInput> inputs = parseFiles(request.path("files"), sourceRoot, parser);
            for (ParsedInput input : inputs) {
                for (JsonNode reference : input.references()) {
                    results.add(resolveReference(input, reference));
                }
            }
            response.put("status", "OK");
        } catch (Exception exception) {
            response.put("status", "ERROR");
            response.put("error_code", exception.getClass().getSimpleName());
            response.put("message", safeMessage(exception));
        }
        JSON.writeValue(System.out, response);
    }

    private static List<ParsedInput> parseFiles(JsonNode files, Path sourceRoot, JavaParser parser) throws IOException {
        List<ParsedInput> parsed = new ArrayList<>();
        if (!files.isArray()) {
            throw new IllegalArgumentException("files must be an array");
        }
        for (JsonNode file : files) {
            String originalPath = requiredText(file, "file_path");
            String stagedPath = requiredText(file, "staged_path");
            Path candidate = sourceRoot.resolve(stagedPath).normalize();
            if (!candidate.startsWith(sourceRoot) || !Files.isRegularFile(candidate)) {
                throw new IllegalArgumentException("staged file is outside source_root or missing");
            }
            candidate = candidate.toRealPath();
            if (!candidate.startsWith(sourceRoot)) {
                throw new IllegalArgumentException("staged file resolves outside source_root");
            }
            ParseResult<CompilationUnit> result = parser.parse(candidate);
            if (result.getResult().isEmpty()) {
                continue;
            }
            parsed.add(new ParsedInput(originalPath, result.getResult().orElseThrow(), file.path("references")));
        }
        return parsed;
    }

    private static ObjectNode resolveReference(ParsedInput input, JsonNode reference) {
        ObjectNode result = JSON.createObjectNode();
        result.put("file_path", input.filePath());
        result.put("reference_index", reference.path("reference_index").asInt(-1));
        result.put("status", "UNRESOLVED");
        result.put("confidence", 1.0);
        ObjectNode evidence = result.putObject("evidence");
        evidence.put("strategy", "javaparser-symbol-solver");
        evidence.put("worker_version", WORKER_VERSION);

        String kind = reference.path("reference_kind").asText("");
        int line = reference.path("start_line").asInt(-1);
        int column = reference.path("start_column").asInt(-1) + 1; // Python/Tree-sitter columns are 0-based.
        String member = reference.path("member_name").asText("");
        int argumentCount = reference.path("argument_count").asInt(-1);

        try {
            if ("CALL".equals(kind) && reference.path("constructor").asBoolean(false)) {
                ObjectCreationExpr expression = closest(input.unit().findAll(ObjectCreationExpr.class), line, column,
                        argumentCount, null);
                if (expression == null) {
                    evidence.put("reason", "matching constructor call site not found");
                    return result;
                }
                ResolvedConstructorDeclaration declaration = expression.resolve();
                result.put("status", "RESOLVED");
                result.put("owner_qualified_name", declaration.declaringType().getQualifiedName());
                result.put("member_name", "<init>");
                addParameters(result, declaration.getNumberOfParams(), i -> declaration.getParam(i).getType().describe());
                return result;
            }
            if ("CALL".equals(kind)) {
                MethodCallExpr expression = closest(input.unit().findAll(MethodCallExpr.class), line, column,
                        argumentCount, member);
                if (expression == null) {
                    evidence.put("reason", "matching method call site not found");
                    return result;
                }
                ResolvedMethodDeclaration declaration = expression.resolve();
                result.put("status", "RESOLVED");
                result.put("owner_qualified_name", declaration.declaringType().getQualifiedName());
                result.put("member_name", declaration.getName());
                addParameters(result, declaration.getNumberOfParams(), i -> declaration.getParam(i).getType().describe());
                return result;
            }
            evidence.put("reason", "reference kind is not handled by the semantic worker");
        } catch (RuntimeException exception) {
            result.put("status", "UNRESOLVED");
            evidence.put("reason", exception.getClass().getSimpleName());
        }
        return result;
    }

    private static <T> T closest(List<T> nodes, int line, int column, int argumentCount, String member) {
        return nodes.stream()
                .filter(node -> {
                    var range = ((com.github.javaparser.ast.Node) node).getRange();
                    if (range.isEmpty() || range.get().begin.line != line) {
                        return false;
                    }
                    if (node instanceof MethodCallExpr call) {
                        return member == null || call.getNameAsString().equals(member);
                    }
                    return member == null;
                })
                .filter(node -> {
                    if (node instanceof MethodCallExpr call) {
                        return argumentCount < 0 || call.getArguments().size() == argumentCount;
                    }
                    if (node instanceof ObjectCreationExpr creation) {
                        return argumentCount < 0 || creation.getArguments().size() == argumentCount;
                    }
                    return false;
                })
                .min(Comparator.comparingInt(node -> {
                    var range = ((com.github.javaparser.ast.Node) node).getRange().orElseThrow();
                    return Math.abs(range.begin.column - column);
                }))
                .orElse(null);
    }

    private static void addParameters(ObjectNode result, int count, IntToString mapper) {
        ArrayNode parameters = result.putArray("parameter_types");
        for (int i = 0; i < count; i++) {
            parameters.add(mapper.apply(i));
        }
    }

    private static String requiredText(JsonNode node, String field) {
        String value = node.path(field).asText("");
        if (value.isBlank()) {
            throw new IllegalArgumentException("missing " + field);
        }
        return value;
    }

    private static String safeMessage(Exception exception) {
        String message = exception.getMessage();
        if (message == null || message.isBlank()) {
            return "semantic worker failed";
        }
        return message.replaceAll("[\\r\\n\\t]", " ").substring(0, Math.min(message.length(), 300));
    }

    @FunctionalInterface
    private interface IntToString {
        String apply(int index);
    }

    private record ParsedInput(String filePath, CompilationUnit unit, JsonNode references) {}
}
